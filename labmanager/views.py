from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.views import LoginView
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
import math
from .forms import *
from .models import *
from .reference_standards import REFERENCE_STANDARDS
from datetime import timedelta
import calendar
from .excel_export import export_certificate_to_excel, get_excel_file
from .calculation_export import build_calculation_workbook, calculation_filename
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.http import FileResponse, Http404
from django.core.exceptions import PermissionDenied
import logging

import json
import re
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from .extractor import (
    extract, ExtractError,
    pick_serial, pick_range, pick_manufacturer, pick_accuracy
)
from .contract_pdf import build_pdf, save_to_documents




logger = logging.getLogger(__name__)

def is_lab_head(user):
    return user.is_authenticated and user.is_lab_head

def _notify_new_assignments(job, line_items, previous=None):
    previous = previous or {}
    totals = {}
    for li in line_items:
        if previous.get(li.pk) == li.assigned_to_id:
            continue
        entry = totals.setdefault(li.assigned_to_id, [li.assigned_to, 0])
        entry[1] += li.quantity or 0
    for technician, quantity in totals.values():
        Notification.send(technician, f"Job {job.job_number}: {quantity} instrument(s) assigned to you.", job=job)


# ---------- Auth ----------

def signup_view(request):
    if request.method == "POST":
        form = SignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            return redirect("dashboard")
    else:
        form = SignUpForm()
    return render(request, "labmanager/signup.html", {"form": form})


class RoleAwareLoginView(LoginView):
    template_name = "labmanager/login.html"


# ---------- Dashboard ----------

@login_required
def dashboard(request):
    if request.user.is_lab_head:
        jobs = Job.objects.all()
    else:
        jobs = Job.objects.filter(line_items__assigned_to=request.user).distinct()
    jobs = jobs.select_related("contract_review")
    # --- Filters (all optional, combine with AND) ---
    search_query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    if search_query:
        jobs = jobs.filter(
            Q(job_number__icontains=search_query)
            | Q(customer_name__icontains=search_query)
            | Q(po_number__icontains=search_query)
            | Q(certificates__number__icontains=search_query)
        )


    if date_from:
        jobs = jobs.filter(committed_date__gte=date_from)
    if date_to:
        jobs = jobs.filter(committed_date__lte=date_to)

    jobs = jobs.distinct()

    # certificates_assigned_count is a Python property (not a DB field), so
    # assignment status is computed here rather than filtered in the ORM.
    jobs_list = list(jobs)
    complete_count = 0
    partial_count = 0
    unassigned_count = 0

    for job in jobs_list:
        assigned = job.certificates_assigned_count
        job.assignment_percent = int(round((assigned / job.quantity) * 100)) if job.quantity else 0
        if assigned <= 0:
            job.assignment_status = "unassigned"
            unassigned_count += 1
        elif assigned < job.quantity:
            job.assignment_status = "partial"
            partial_count += 1
        else:
            job.assignment_status = "complete"
            complete_count += 1

    if status_filter in ("complete", "partial", "unassigned"):
        jobs_list = [j for j in jobs_list if j.assignment_status == status_filter]

    total_jobs = len(jobs_list) if not status_filter else (complete_count + partial_count + unassigned_count)

    # Rejected contracts have no job, so they are added to the table separately.
    if request.user.is_lab_head and not status_filter:
        rejected = _rejected_contracts(search_query, date_from, date_to)
        jobs_list = sorted(jobs_list + rejected, key=lambda row: row.created_at, reverse=True)


    context = {
        "jobs": jobs_list,
        "search_query": search_query,
        "status_filter": status_filter,
        "date_from": date_from,
        "date_to": date_to,
        "total_jobs": total_jobs,
        "complete_count": complete_count,
        "partial_count": partial_count,
        "unassigned_count": unassigned_count,
    }
    return render(request, "labmanager/dashboard.html", context)


def _contract_review_data(post):
    """Contract Review pop-up fields (prefixed cr_)."""
    return {k: post.getlist(k) for k in post if k.startswith("cr_") and k != "cr_decision"}


def _rejected_contracts(search, date_from, date_to):
    rows = []
    for review in ContractReview.objects.filter(status=ContractReview.Status.REJECTED, job__isnull=True):
        info = review.data.get("job", {})
        text = f"{info.get('customer_name', '')} {info.get('po_number', '')}".lower()
        committed = info.get("committed_date", "")
        if search and search.lower() not in text:
            continue
        if date_from and (not committed or committed < date_from):
            continue
        if date_to and (not committed or committed > date_to):
            continue
        review.is_rejected = True
        review.info = info
        rows.append(review)
    return rows

def _rejected_line_forms(post, formset):
    """Line item forms whose pop-up instrument row is marked Rejected."""
    indexes = {
        line for line, status in zip(post.getlist("cr_instrument_line"), post.getlist("cr_instrument_status"))
        if status == "Rejected" and line
    }
    return [f for i, f in enumerate(formset.forms) if str(i) in indexes and f.cleaned_data]

def _not_all_accepted(post):
    """True if any section or instrument row is Rejected or on Hold."""
    statuses = post.getlist("cr_review_status") + post.getlist("cr_instrument_status")
    return any(s != "Accepted" for s in statuses)

def _all_instruments_rejected(post):
    statuses = post.getlist("cr_instrument_status")
    return bool(statuses) and all(s == "Rejected" for s in statuses)

@login_required
@user_passes_test(is_lab_head)
def job_create(request):
    if request.method == "POST":
        job_form = JobForm(request.POST)
        # Validate against an unsaved placeholder instance first, so nothing
        # touches the database unless the whole form is valid.
        line_item_formset = JobLineItemFormSet(request.POST, instance=Job(), prefix="line_items")
        doc_formset = JobDocumentFormSet(request.POST, request.FILES, instance=Job(), prefix="documents")

        decision = request.POST.get("cr_decision")

        if decision == "reject":
            # Keep a record of the review, but create no job.
            data = _contract_review_data(request.POST)
            data["job"] = {
                k: request.POST.get(k) or request.POST.get(f"cr_{k}", "")
                for k in ("customer_name", "po_number", "quantity", "committed_date")
            }
            ContractReview.objects.create(data=data, status=ContractReview.Status.REJECTED)
            messages.success(request, "Contract rejected. No job was created.")
            return redirect("dashboard")

        valid = (
            decision in ("accept", "partial")
            and job_form.is_valid()
            and line_item_formset.is_valid()
            and doc_formset.is_valid()
        )
        rejected_forms, new_quantity = [], None

        if valid and decision == "accept" and _not_all_accepted(request.POST):
            messages.error(request, "Some rows are Rejected or on Hold. Use Partial Accept, or mark them Accepted.")
            valid = False

        if valid and decision == "partial":
            rejected_forms = _rejected_line_forms(request.POST, line_item_formset)
            kept = [f for f in line_item_formset.forms if f.cleaned_data and f not in rejected_forms]
            new_quantity = job_form.cleaned_data["quantity"] - sum(
                f.cleaned_data.get("quantity") or 0 for f in rejected_forms
            )
            if not _not_all_accepted(request.POST):
                messages.error(request, "Every row is Accepted. Use Accept instead.")
                valid = False
            elif _all_instruments_rejected(request.POST) or new_quantity <= 0 or (rejected_forms and not kept):
                messages.error(request, "Every instrument is rejected. Use Reject instead.")
                valid = False

        if decision and not valid:
            errors = [f"{f}: {' '.join(e)}" for f, e in job_form.errors.items()]
            for i, row in enumerate(line_item_formset.errors, 1):
                errors += [f"Line {i} {f}: {' '.join(e)}" for f, e in row.items()]
            errors += list(line_item_formset.non_form_errors())
            errors += [f"Document {f}: {' '.join(e)}" for row in doc_formset.errors for f, e in row.items()]
            if errors:
                messages.error(request, "Job not created. " + " | ".join(errors))

        if valid:
            with transaction.atomic():
                job = job_form.save(commit=False)
                job.created_by = request.user
                if new_quantity is not None:
                    job.quantity = new_quantity
                job.save()
                job_form.save_m2m()

                if rejected_forms:
                    # Skip the rejected rows, and drop instruments no accepted row uses.
                    for f in rejected_forms:
                        f.cleaned_data["DELETE"] = True
                    job.instruments.remove(*(
                        {f.cleaned_data["instrument"] for f in rejected_forms}
                        - {f.cleaned_data["instrument"] for f in kept}
                    ))

                # Generate the fixed pool of certificates for this job's quantity.
                for _ in range(job.quantity):
                    Certificate.objects.create(job=job)

                line_item_formset.instance = job
                doc_formset.instance = job
                line_items = line_item_formset.save()
                for li in line_items:
                    li.assign_certificates()
                doc_formset.save()
                _notify_new_assignments(job, line_items)
                review_data = _contract_review_data(request.POST)
                review =ContractReview.objects.create(
                    job=job,
                    data=review_data,
                    status=ContractReview.Status.PARTIAL if decision == "partial" else ContractReview.Status.ACCEPTED,
                )
                save_to_documents(job, review)

            messages.success(request, f"Job {job.job_number} created with {job.quantity} certificates.")
            return redirect("dashboard")
    else:
        job_form = JobForm()
        line_item_formset = JobLineItemFormSet(prefix="line_items")
        doc_formset = JobDocumentFormSet(prefix="documents")

    next_job_number = Job.generate_job_number()
    return render(
        request,
        "labmanager/job_form.html",
        {
            "job_form": job_form,
            "line_item_formset": line_item_formset,
            "doc_formset": doc_formset,
            "next_job_number": next_job_number,
            "cr_data": _contract_review_data(request.POST),
        },
    )


@login_required
@user_passes_test(is_lab_head)
def job_edit(request, pk):

    job = get_object_or_404(Job, pk=pk)

    if request.method == "POST":

        job_form = JobForm(
            request.POST,
            instance=job
        )

        line_item_formset = JobLineItemFormSet(
            request.POST,
            instance=job,
            prefix="line_items",
        )

        doc_formset = JobDocumentFormSet(
            request.POST,
            request.FILES,
            instance=job,
            prefix="documents",
        )

        decision = request.POST.get("cr_decision")
        not_accepted = _not_all_accepted(request.POST)
        decision_error = {
            "accept": not_accepted and "Some rows are Rejected or on Hold. Use Partial Accept.",
            "partial": (
                "Every instrument is rejected. Use Reject." if _all_instruments_rejected(request.POST)
                else not not_accepted and "Every row is Accepted. Use Accept."
            ),
            "reject": "",
        }.get(decision, "Choose Accept, Partial Accept or Reject in the Contract Review.")
        if decision_error:
            messages.error(request, decision_error)

        if (
            job_form.is_valid()
            and line_item_formset.is_valid()
            and doc_formset.is_valid()
            and not decision_error
        ):

            with transaction.atomic():
                old_quantity = job.quantity
                job = job_form.save()
                new_quantity = job.quantity
                line_item_formset.instance = job
                previous_assignments = {li.pk: li.assigned_to_id for li in job.line_items.all()}
                line_items = line_item_formset.save()
                _notify_new_assignments(job, line_items, previous_assignments)
                for upload in request.FILES.getlist("new_documents"):
                    JobDocument.objects.create(
                        job=job, name=upload.name.rsplit(".", 1)[0][:200], file=upload
                    )
                doc_formset.instance = job
                doc_formset.save()

                current_certificate_count = (
                    job.certificates.count()
                )

                # Increase certificates
                if new_quantity > current_certificate_count:

                    for _ in range(
                        new_quantity - current_certificate_count
                    ):
                        Certificate.objects.create(
                            job=job
                        )

                # Decrease certificates
                elif new_quantity < current_certificate_count:

                    excess_count = (
                        current_certificate_count -
                        new_quantity
                    )

                    unused_certificates = list(
                        job.certificates
                        .filter(
                            line_item__isnull=True
                        )
                        .order_by("-number")[:excess_count]
                    )

                    for certificate in unused_certificates:
                        certificate.delete()

                # -------------------------------------------------
                # HANDLE LINE ITEM CERTIFICATE ASSIGNMENT
                # -------------------------------------------------

                for line_item in (
                    job.line_items.all().order_by("id")
                ):

                    required_count = (
                        line_item.quantity or 0
                    )

                    assigned_count = (
                        line_item.certificates.count()
                    )

                    # Too many certificates assigned
                    if assigned_count > required_count:

                        excess = (
                            assigned_count -
                            required_count
                        )

                        certificates = list(
                            line_item.certificates
                            .order_by("-number")[:excess]
                        )

                        for certificate in certificates:

                            certificate.line_item = None

                            certificate.save(
                                update_fields=[
                                    "line_item"
                                ]
                            )

                    # Not enough certificates assigned
                    elif assigned_count < required_count:

                        needed = (
                            required_count -
                            assigned_count
                        )

                        available = (
                            job.certificates
                            .filter(
                                line_item__isnull=True
                            )
                            .order_by("number")[:needed]
                        )

                        for certificate in available:

                            certificate.line_item = line_item

                            certificate.reference_procedure = (
                                line_item.reference_procedure
                            )

                            certificate.uuc_full_scale = (
                                line_item.range_to
                            )

                            certificate.uuc_unit = (
                                line_item.unit or ""
                            )

                            certificate.save(
                                update_fields=[
                                    "line_item",
                                    "reference_procedure",
                                    "uuc_full_scale",
                                    "uuc_unit",
                                    "pressure_media",
                                ]
                            )

                # -------------------------------------------------
                # FINAL ASSIGNMENT PASS
                # -------------------------------------------------

                for line_item in (
                    job.line_items.all().order_by("id")
                ):
                    line_item.assign_certificates()
                    line_item.sync_pressure_media()

                review_data = _contract_review_data(request.POST)
                review, _ =ContractReview.objects.update_or_create(
                    job=job,
                    defaults={
                        "data": review_data,
                        "status": {
                            "accept": ContractReview.Status.ACCEPTED,
                            "partial": ContractReview.Status.PARTIAL,
                            "reject": ContractReview.Status.REJECTED,
                        }[decision],
                    },
                )  
                save_to_documents(job, review)      

            messages.success(
                request,
                f"Job {job.job_number} updated successfully."
            )

            return redirect("dashboard")
        else:
            messages.error(
                request,
                "Changes were not saved. Please fix the errors highlighted below."
            )

    else:

        job_form = JobForm(
            instance=job
        )

        line_item_formset = JobLineItemFormSet(
            instance=job,
            prefix="line_items",
        )

        doc_formset = JobDocumentFormSet(
            instance=job,
            prefix="documents",
        )

    return render(
        request,
        "labmanager/job_edit.html",
        {
            "job": job,
            "job_form": job_form,
            "line_item_formset": line_item_formset,
            "doc_formset": doc_formset,
            "cr_data": _contract_review_data(request.POST) if request.method == "POST"
                else getattr(getattr(job, "contract_review", None), "data", {}),
            "cr_prefill": request.method != "POST",
        },
    )


@login_required
def job_detail(request, pk):
    job = get_object_or_404(Job, pk=pk)

    if request.user.is_lab_head:
        visible_line_items = job.line_items.all()
        visible_certificates = job.certificates.all()

    else:
        # Only line items assigned to this technician
        visible_line_items = job.line_items.filter(
            assigned_to=request.user
        )

        # Only certificates belonging to those assigned line items
        visible_certificates = job.certificates.filter(
            line_item__assigned_to=request.user
        )

        if not visible_line_items.exists():
            messages.error(
                request,
                "You do not have access to that job."
            )
            return redirect("dashboard")

    return render(
        request,
        "labmanager/job_detail.html",
        {
            "job": job,
            "visible_line_items": visible_line_items,
            "visible_certificates": visible_certificates,
        },
    )


# ---------- Certificates ----------

def _can_edit_certificate(user, certificate):
    if user.is_lab_head:
        return True
    return bool(certificate.line_item and certificate.line_item.assigned_to_id == user.id)

def _sync_certificate_to_excel(request, certificate):
    """
    Add the certificate to the master calibration register, or update its
    existing row (matched on Cert. No) so re-submissions never create duplicates.

    A failure here (Excel not installed, file locked, ...) must never block
    the approval workflow, so errors are reported as a warning only.
    """
    try:
        export_certificate_to_excel(certificate)
        return True
    except Exception:
        logger.exception("Excel sync failed for certificate %s", certificate.number)
        messages.warning(
            request,
            f"Certificate {certificate.number} was sent for approval, but it could not be "
            f"written to the Excel register. Please make sure the register file is not "
            f"locked and Excel is available, then contact the administrator."
        )
        return False

def _is_certificate_locked(user, certificate):
    if certificate.is_approved:
        return True
    return user.is_technician and certificate.is_pending_approval


def add_months(base_date, months):
    """
    Add a number of months to a date while keeping the day valid.

    Example:
    31 January + 1 month = 28 February
    31 January + 2 months = 31 March
    """
    month_index = base_date.month - 1 + months

    year = base_date.year + month_index // 12
    month = month_index % 12 + 1

    last_day = calendar.monthrange(year, month)[1]
    day = min(base_date.day, last_day)

    return base_date.replace(
        year=year,
        month=month,
        day=day,
    )


def calculate_re_calibration_date(certificate, calibration_date):
    """
    Calculate the re-calibration date using the calibration
    validity configured on the certificate's Job Line Item.
    """

    if not calibration_date:
        return None

    line_item = certificate.line_item

    if not line_item:
        return None

    value = line_item.calibration_validity_value
    unit = line_item.calibration_validity_unit

    if not value or not unit:
        return None

    if unit == "days":
        return calibration_date + timedelta(days=value)

    if unit == "months":
        return add_months(calibration_date, value)

    if unit == "years":
        return add_months(calibration_date, value * 12)

    return None


@login_required
def certificate_detail(request, pk):
    certificate = get_object_or_404(
        Certificate.objects.select_related("line_item"),
        pk=pk
    )

    if not _can_edit_certificate(request.user, certificate):
        messages.error(
            request,
            "You do not have access to that certificate."
        )
        return redirect("dashboard")

    locked = _is_certificate_locked(request.user, certificate)

    if request.method == "POST":
        posted = request.POST
        if locked:
            messages.error(request, f"Certificate {certificate.number} is locked and can't be edited.")
            return redirect("certificate_detail", pk=certificate.pk)
        if ("approve" in posted or "return_to_technician" in posted) and not request.user.is_lab_head:
            messages.error(request, "Only the Lab Head can approve certificates.")
            return redirect("certificate_detail", pk=certificate.pk)
        if "send_for_approval" in posted and not request.user.is_technician:
            messages.error(request, "Only the assigned technician can send for approval.")
            return redirect("certificate_detail", pk=certificate.pk)

    ResultFormSet = get_calibration_result_formset(certificate)

    cert_form = CertificateForm(
        request.POST or None,
        instance=certificate,
        user=request.user,
    )

    result_formset = ResultFormSet(
        request.POST or None,
        instance=certificate,
        prefix="results"
    )

    if request.method == "POST":

        if cert_form.is_valid() and result_formset.is_valid():

            # =========================================================
            # SAVE CERTIFICATE
            # =========================================================

            certificate = cert_form.save(commit=False)

            # Automatically calculate re-calibration date
            # from the Job Line Item validity settings.
            if certificate.calibration_date:
                certificate.re_calibration_date = (
                    calculate_re_calibration_date(
                        certificate,
                        certificate.calibration_date,
                    )
                )
            else:
                certificate.re_calibration_date = None

            certificate.save()

            # =========================================================
            # SAVE CALIBRATION RESULT ROWS
            # =========================================================

            # Do NOT call result_formset.save() yet.
            # First calculate Mean and Deviation and then save
            # every result instance explicitly.

            result_instances = result_formset.save(commit=False)

            # ---------------------------------------------------------
            # Handle deleted rows
            # ---------------------------------------------------------

            for obj in result_formset.deleted_objects:
                obj.delete()

            # ---------------------------------------------------------
            # Calculate and save each result
            # ---------------------------------------------------------

            for result_form, result_instance in zip(
                result_formset.forms,
                result_instances
            ):

                # Skip rows marked for deletion
                if result_form.cleaned_data.get("DELETE"):
                    continue

                applied = result_form.cleaned_data.get(
                    "applied_value"
                )
                upward = result_form.cleaned_data.get(
                    "upward_reading"
                )
                downward = result_form.cleaned_data.get(
                    "downward_reading"
                )

                # -----------------------------------------------------
                # Normalize values
                # -----------------------------------------------------

                applied = (
                    str(applied).strip()
                    if applied is not None
                    else ""
                )

                upward = (
                    str(upward).strip()
                    if upward is not None
                    else ""
                )

                downward = (
                    str(downward).strip()
                    if downward is not None
                    else ""
                )

                # -----------------------------------------------------
                # Calculate Mean and Deviation only when all
                # three readings are available.
                # -----------------------------------------------------

                if applied and upward and downward:

                    try:
                        applied_decimal = Decimal(applied)
                        upward_decimal = Decimal(upward)
                        downward_decimal = Decimal(downward)

                        mean = (
                            upward_decimal + downward_decimal
                        ) / Decimal("2")

                        deviation = (
                            applied_decimal - mean
                        )

                        mean = mean.quantize(
                            Decimal("0.0001"),
                            rounding=ROUND_HALF_UP
                        )

                        deviation = deviation.quantize(
                            Decimal("0.0001"),
                            rounding=ROUND_HALF_UP
                        )

                        result_instance.mean_value = str(mean)
                        result_instance.deviation = str(deviation)

                    except (
                        InvalidOperation,
                        ValueError,
                        TypeError
                    ):
                        # If a value cannot be converted to Decimal,
                        # do not crash the whole certificate.
                        result_instance.mean_value = ""
                        result_instance.deviation = ""

                else:
                    # Incomplete rows are allowed.
                    # Keep Mean and Deviation empty until all
                    # three readings have been entered.
                    result_instance.mean_value = ""
                    result_instance.deviation = ""

                # -----------------------------------------------------
                # SAVE RESULT TO DATABASE
                # -----------------------------------------------------

                result_instance.save()

            # =========================================================
            # AUTO-CALCULATE MEAN, DEVIATION AND EXPANDED UNCERTAINTY
            # =========================================================

            for warning in recalculate_certificate_results(certificate):
                messages.warning(request, warning)

            # =========================================================
            # SAVE BUTTON ACTIONS
            # =========================================================

            # Calculate Uncertainty
            if "calculate_uncertainty" in request.POST:
                return redirect(
                    "uncertainty",
                    pk=certificate.pk
                )
            
            if "send_for_approval" in request.POST:
                ok, text = certificate.submit_for_approval(request.user)
                if ok:
                    # Add (first submission) or update (re-submission after the Lab Head returned it) this certificate's row in Excel.
                    certificate.refresh_from_db()
                    _sync_certificate_to_excel(request, certificate)
            elif "approve" in request.POST:
                ok, text = certificate.approve(request.user)
            elif "return_to_technician" in request.POST:
                ok, text = certificate.return_to_technician(request.user)
            else:
                ok = text = None

            if text:
                (messages.success if ok else messages.error)(request, text)
                if ok:
                    return redirect("job_detail", pk=certificate.job_id)
                return redirect("certificate_detail", pk=certificate.pk)

            # Normal Save
            messages.success(
                request,
                f"Certificate {certificate.number} updated."
            )

            return redirect("certificate_detail",pk=certificate.pk)

        else:
            # ---------------------------------------------------------
            # Debug validation errors
            # ---------------------------------------------------------

            print("CERTIFICATE FORM ERRORS:")
            print(cert_form.errors)

            print("RESULT FORMSET ERRORS:")
            print(result_formset.errors)

            print("RESULT FORMSET NON-FORM ERRORS:")
            print(result_formset.non_form_errors())

    return render(
        request,
        "labmanager/certificate_detail.html",
        {
            "certificate": certificate,
            "cert_form": cert_form,
            "result_formset": result_formset,
            "locked": locked,
            "reference_standards": REFERENCE_STANDARDS,
        },
    )



@login_required
def certificate_print(request, pk):
    certificate = get_object_or_404(
        Certificate.objects.select_related(
            "job",
            "line_item",
            "line_item__instrument",
        ).prefetch_related("results"),
        pk=pk,
    )

    if not _can_edit_certificate(request.user, certificate):
        messages.error(
            request,
            "You do not have access to that certificate."
        )
        return redirect("dashboard")

    if not certificate.is_approved:
        messages.error(request, f"Certificate {certificate.number} must be approved before it can be printed.")
        return redirect("certificate_detail", pk=certificate.pk)

    return render(
        request,
        "labmanager/certificate_print.html",
        {
            "certificate": certificate,
            "results": certificate.results.all(),
        },
    )


# ---------- Instruments ----------

@login_required
@user_passes_test(is_lab_head)
def instrument_list(request):
    if request.method == "POST":
        form = InstrumentForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Instrument added.")
            return redirect("instrument_list")
    else:
        form = InstrumentForm()
    instruments = Instrument.objects.all()
    return render(request, "labmanager/instruments.html", {"form": form, "instruments": instruments})


@login_required
@user_passes_test(is_lab_head)
def instrument_toggle(request, pk):
    instrument = get_object_or_404(Instrument, pk=pk)
    instrument.is_active = not instrument.is_active
    instrument.save(update_fields=["is_active"])
    return redirect("instrument_list")


# ---------- Technicians ----------

@login_required
@user_passes_test(is_lab_head)
def technician_list(request):
    if request.method == "POST":
        form = TechnicianForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Technician added.")
            return redirect("technician_list")
    else:
        form = TechnicianForm()
    technicians = User.objects.filter(role=User.Role.TECHNICIAN, is_superuser=False)
    return render(request, "labmanager/technicians.html", {"form": form, "technicians": technicians})


@login_required
@user_passes_test(is_lab_head)
def technician_toggle(request, pk):
    technician = get_object_or_404(User, pk=pk, role=User.Role.TECHNICIAN)
    technician.is_active = not technician.is_active
    technician.save(update_fields=["is_active"])
    return redirect("technician_list")


# ---------- Master Data ----------

@login_required
def master_data_list(request):
    """Lab Heads can view and add records; Lab Technicians get a read-only list."""
    can_manage = request.user.is_lab_head
    show_modal = False
    if request.method == "POST":
        if not can_manage:
            raise PermissionDenied("Read-only access: only Lab Heads can modify master data.")
        form = MasterDataForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "Master data record added.")
            return redirect("master_data_list")
        show_modal = True
    else:
        form = MasterDataForm()
    records = MasterData.objects.all()
    return render(request, "labmanager/master_data.html", {
        "form": form if can_manage else None,
        "records": records,
        "show_modal": show_modal and can_manage,
        "edit_record": None,
        "can_manage": can_manage,
    })

@login_required
@user_passes_test(is_lab_head)
def master_data_edit(request, pk):
    """Same pop-up as Add, pre-filled with the record; Save updates it in place."""
    record = get_object_or_404(MasterData, pk=pk)
    old_pdf_name = record.pdf_document.name if record.pdf_document else ""
    if request.method == "POST":
        form = MasterDataForm(request.POST, request.FILES, instance=record)
        if form.is_valid():
            updated = form.save()
            # A new PDF replaces the old one: remove the old file from disk.
            new_pdf_name = updated.pdf_document.name if updated.pdf_document else ""
            if old_pdf_name and old_pdf_name != new_pdf_name:
                updated.pdf_document.storage.delete(old_pdf_name)
            messages.success(request, "Master data record updated.")
            return redirect("master_data_list")
    else:
        form = MasterDataForm(instance=record)
    return render(request, "labmanager/master_data.html", {
        "form": form,
        "records": MasterData.objects.all(),
        "show_modal": True,
        "edit_record": record,
        "can_manage": True, 
    })


@login_required
@user_passes_test(is_lab_head)
@require_POST
def master_data_delete(request, pk):
    """Permanently remove the record and its uploaded PDF."""
    record = get_object_or_404(MasterData, pk=pk)
    label = record.document_number
    if record.pdf_document:
        record.pdf_document.delete(save=False)
    record.delete()
    messages.success(request, f"Master data record {label} deleted.")
    return redirect("master_data_list")


@login_required
def master_data_download(request, pk):
    record = get_object_or_404(MasterData, pk=pk)
    if not record.pdf_document:
        raise Http404("No PDF uploaded for this record.")
    try:
        handle = record.pdf_document.open("rb")
    except FileNotFoundError:
        raise Http404("The PDF file is missing on the server.")
    filename = record.pdf_document.name.rsplit("/", 1)[-1]
    return FileResponse(handle, as_attachment=True, filename=filename, content_type="application/pdf")


# ================================================================
# UNCERTAINTY / CMC HELPERS
# ================================================================

CMC_TABLE = {
    "Pneumatic": [
        (Decimal("-0.95"), Decimal("0"), Decimal("0.10")),
        (Decimal("0"), Decimal("30"), Decimal("0.080")),
        (Decimal("30"), Decimal("100"), Decimal("0.020")),
    ],
    "Hydraulic": [
        (Decimal("0"), Decimal("0.6"), Decimal("0.080")),
        (Decimal("6"), Decimal("60"), Decimal("0.020")),
        (Decimal("60"), Decimal("1000"), Decimal("0.025")),
    ],
}


# ================================================================
# PRESSURE UNIT CONVERSION
# ================================================================

UNIT_TO_BAR = {
    "bar": Decimal("1"),
    "psi": Decimal("1") / Decimal("14.5038"),
    "kpa": Decimal("1") / Decimal("100"),
    "mpa": Decimal("10"),
    "kg/cm2": Decimal("1") / Decimal("1.01972"),
}


def convert_to_bar(value, unit):
    """
    Convert a pressure value FROM the UUC unit TO bar.

    Used for CMC selection because the CMC table
    is defined in bar.
    """

    if value is None:
        return None

    try:
        value = Decimal(str(value))
    except (TypeError, ValueError, ArithmeticError):
        return None

    unit_key = (unit or "bar").strip().lower()

    factor = UNIT_TO_BAR.get(unit_key)

    if factor is None:
        return None

    return value * factor


def convert_from_bar(value, unit):
    """
    Convert a pressure value FROM bar TO the UUC unit.

    Used for the Reference Instrument Range so that
    it is in the same unit as the calibration readings.
    """

    if value is None:
        return None

    try:
        value = Decimal(str(value))
    except (TypeError, ValueError, ArithmeticError):
        return None

    unit_key = (unit or "bar").strip().lower()

    factor = UNIT_TO_BAR.get(unit_key)

    if factor is None or factor == 0:
        return None

    return value / factor

def get_cmc(applied_pressure, uuc_unit, pressure_media):

    applied_bar = convert_to_bar(
        applied_pressure,
        uuc_unit,
    )

    if applied_bar is None:
        return None

    media = (pressure_media or "").strip().lower()

    if media == "pneumatic":

        if Decimal("-0.95") <= applied_bar < Decimal("0"):
            return Decimal("0.10")

        if Decimal("0") <= applied_bar <= Decimal("30"):
            return Decimal("0.080")

        if Decimal("30") < applied_bar <= Decimal("100"):
            return Decimal("0.020")

    elif media == "hydraulic":

        if Decimal("0") <= applied_bar <= Decimal("0.6"):
            return Decimal("0.080")

        # 0.6 to 6 bar has no supplied CMC

        if Decimal("6") < applied_bar <= Decimal("60"):
            return Decimal("0.020")

        if Decimal("60") < applied_bar <= Decimal("1000"):
            return Decimal("0.025")

    return None



def calculate_uncertainty_for_result(
    result,
    certificate,
):
    """
    Calculate all uncertainty components for one calibration result.

    Important unit rules:

    - Applied pressure is in the UUC unit.
    - CMC selection uses applied pressure converted to bar.
    - Reference Instrument Range is stored in bar.
    - Reference Instrument Range is converted FROM bar TO UUC unit
      before calculating Std. Un. for Press Tx.
    """

    # m1 = result.upward_reading
    # m2 = result.downward_reading
    # applied = result.applied_value

    # if (
    #     m1 is None
    #     or m2 is None
    #     or applied is None
    # ):
    #     return None

    # m1 = Decimal(str(m1))
    # m2 = Decimal(str(m2))
    # applied = Decimal(str(applied))
    m1 = result.upward_reading
    m2 = result.downward_reading
    applied = result.applied_value

    # CalibrationResult fields are CharFields, therefore an empty
    # HTML input is stored as "" rather than None.
    m1 = str(m1).strip() if m1 is not None else ""
    m2 = str(m2).strip() if m2 is not None else ""
    applied = str(applied).strip() if applied is not None else ""

    # Do not calculate uncertainty for an empty or incomplete row.
    if not m1 or not m2 or not applied:
        return None

    try:
        m1 = Decimal(m1)
        m2 = Decimal(m2)
        applied = Decimal(applied)

    except (InvalidOperation, ValueError, TypeError):
        return None

    # ------------------------------------------------------------
    # Basic certificate values
    # ------------------------------------------------------------

    unit = certificate.uuc_unit or "bar"
    media = certificate.pressure_media or ""

    reference_range_bar = certificate.reference_instrument_range
    full_scale = certificate.uuc_full_scale

    assumed_resolution = certificate.assumed_resolution

    if reference_range_bar is None:
        return None

    if full_scale is None:
        return None

    if assumed_resolution is None:
        return None

    reference_range_bar = Decimal(str(reference_range_bar))
    full_scale = Decimal(str(full_scale))
    assumed_resolution = Decimal(str(assumed_resolution))

    # ------------------------------------------------------------
    # CMC
    #
    # Applied pressure:
    # UUC unit -> bar
    # ------------------------------------------------------------

    cmc = get_cmc(
        applied,
        unit,
        media,
    )

    if cmc is None:
        return None

    # ------------------------------------------------------------
    # Reference Instrument Range
    #
    # Stored in bar.
    #
    # Convert:
    #
    # bar -> UUC unit
    # ------------------------------------------------------------

    reference_range_uuc = convert_from_bar(
        reference_range_bar,
        unit,
    )

    if reference_range_uuc is None:
        return None

    # ------------------------------------------------------------
    # Repeatability
    #
    # Sample standard deviation of M1 and M2
    # ------------------------------------------------------------

    mean = (m1 + m2) / Decimal("2")

    variance = (
        ((m1 - mean) ** 2) +
        ((m2 - mean) ** 2)
    )

    variance = variance / Decimal("1")

    repeatability = variance.sqrt()

    # ------------------------------------------------------------
    # Hysteresis
    # ------------------------------------------------------------

    hysteresis = m2 - m1

    # ------------------------------------------------------------
    # Standard uncertainty due to hysteresis
    # ------------------------------------------------------------

    u_hysteresis = (
        hysteresis /
        (Decimal("2") * Decimal("3").sqrt())
    )

    # ------------------------------------------------------------
    # Standard uncertainty due to resolution
    # ------------------------------------------------------------

    u_resolution = (
        assumed_resolution /
        Decimal("3").sqrt()
    )

    # ------------------------------------------------------------
    # Standard uncertainty for Pressure Tx
    #
    # Reference range is now in the SAME unit as M1/M2.
    #
    # u = Reference Range × (CMC / 100) / 2
    # ------------------------------------------------------------

    u_pressure_tx = (
        reference_range_uuc *
        (cmc / Decimal("100")) /
        Decimal("2")
    )

    # ------------------------------------------------------------
    # Combined standard uncertainty
    # ------------------------------------------------------------

    combined = (
        (
            u_hysteresis ** 2
            +
            u_resolution ** 2
            +
            u_pressure_tx ** 2
        )
        .sqrt()
    )

    # ------------------------------------------------------------
    # Expanded uncertainty
    # k = 2
    # ------------------------------------------------------------

    expanded = combined * Decimal("2")

    # ------------------------------------------------------------
    # Expanded uncertainty % FSD
    # ------------------------------------------------------------

    if full_scale == 0:
        return None

    expanded_percent = (
        expanded /
        abs(full_scale)
    ) * Decimal("100")

    # ------------------------------------------------------------
    # Maximum expanded uncertainty
    # ------------------------------------------------------------

    maximum = max(
        expanded_percent,
        cmc,
    )

    return {
        "applied": applied,
        "m1": m1,
        "m2": m2,
        "repeatability": repeatability,
        "hysteresis": hysteresis,
        "u_hysteresis": u_hysteresis,
        "u_resolution": u_resolution,
        "reference_range_bar": reference_range_bar,
        "reference_range_uuc": reference_range_uuc,
        "u_pressure_tx": u_pressure_tx,
        "combined": combined,
        "expanded": expanded,
        "expanded_percent": expanded_percent,
        "cmc": cmc,
        "maximum": maximum,
    }


def recalculate_certificate_results(certificate):
    """
    Recalculate Mean, Deviation and Expanded Uncertainty for EVERY
    result row of a certificate and store them.
    If an uncertainty cannot be calculated, the stored value is kept.
    Returns a list of warning messages.
    """

    # Same range/unit inheritance the Uncertainty page performs.
    line_item = certificate.line_item

    if line_item:
        changed_fields = []

        if (
            line_item.range_to is not None
            and certificate.uuc_full_scale != line_item.range_to
        ):
            certificate.uuc_full_scale = line_item.range_to
            changed_fields.append("uuc_full_scale")

        if line_item.unit and certificate.uuc_unit != line_item.unit:
            certificate.uuc_unit = line_item.unit
            changed_fields.append("uuc_unit")

        if changed_fields:
            certificate.save(update_fields=changed_fields)

    # Certificate-level inputs the uncertainty depends on.
    missing_setup = []

    if certificate.reference_instrument_range is None:
        missing_setup.append("Reference Instrument Range")
    if certificate.uuc_full_scale is None:
        missing_setup.append("UUC Full Scale")
    if certificate.assumed_resolution is None:
        missing_setup.append("Resolution / Ratio")
    if not (certificate.pressure_media or "").strip():
        missing_setup.append("Pressure Media")

    warnings = []
    out_of_cmc = []
    not_numeric = []
    any_row_needs_uncertainty = False

    for result in certificate.results.all().order_by("id"):

        applied = str(result.applied_value or "").strip()
        m1 = str(result.upward_reading or "").strip()
        m2 = str(result.downward_reading or "").strip()

        mean_text = ""
        deviation_text = ""

        if applied and m1 and m2:

            # ---------------- Mean and Deviation ----------------
            try:
                mean_d = (Decimal(m1) + Decimal(m2)) / Decimal("2")
                deviation_d = Decimal(applied) - mean_d

                mean_text = str(
                    mean_d.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                )
                deviation_text = str(
                    deviation_d.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                )
            except (InvalidOperation, ValueError, TypeError):
                not_numeric.append(applied)

            # ---------------- Expanded Uncertainty ----------------
            if mean_text:
                any_row_needs_uncertainty = True

                calculation = calculate_uncertainty_for_result(
                    result,
                    certificate,
                )

                if calculation is not None:
                    result.uncertainty = str(
                        calculation["maximum"].quantize(
                            Decimal("0.01"),
                            rounding=ROUND_HALF_UP,
                        )
                    )
                elif not missing_setup:
                    out_of_cmc.append(applied)

        result.mean_value = mean_text
        result.deviation = deviation_text
        result.save(
            update_fields=["mean_value", "deviation", "uncertainty"]
        )

    if not_numeric:
        warnings.append(
            "Mean/Deviation not calculated because Applied, M1 and M2 must "
            "be numbers (Applied: " + ", ".join(not_numeric) + ")."
        )

    if any_row_needs_uncertainty and missing_setup:
        warnings.append(
            "Expanded uncertainty was not updated. Please fill in: "
            + ", ".join(missing_setup)
            + "."
        )
    elif out_of_cmc:
        warnings.append(
            "Expanded uncertainty was not updated for Applied "
            + ", ".join(out_of_cmc)
            + " because that pressure is outside the CMC range for the "
            "selected Pressure Media."
        )

    return warnings

@login_required
def uncertainty(request, pk):

    certificate = get_object_or_404(
        Certificate.objects.select_related(
            "job",
            "line_item",
            "line_item__instrument",
        ).prefetch_related("results"),
        pk=pk,
    )

    if not _can_edit_certificate(request.user, certificate):
        messages.error(
            request,
            "You do not have access to this certificate."
        )
        return redirect("dashboard")

    # -------------------------------------------------------------
    # Inherit current Line Item range/unit
    # -------------------------------------------------------------

    if certificate.line_item:

        changed_fields = []

        line_item = certificate.line_item

        if (
            line_item.range_to is not None
            and certificate.uuc_full_scale != line_item.range_to
        ):
            certificate.uuc_full_scale = line_item.range_to
            changed_fields.append("uuc_full_scale")

        if (
            line_item.unit
            and certificate.uuc_unit != line_item.unit
        ):
            certificate.uuc_unit = line_item.unit
            changed_fields.append("uuc_unit")

        if changed_fields:
            certificate.save(update_fields=changed_fields)

    # -------------------------------------------------------------
    # Calculate uncertainty completely in backend
    # -------------------------------------------------------------

    calculated_results = []

    for result in certificate.results.all():

        calculation = calculate_uncertainty_for_result(
            result,
            certificate,
        )

        calculated_results.append({
            "result": result,
            "calculation": calculation,
        })

    return render(
        request,
        "labmanager/uncertainty.html",
        {
            "certificate": certificate,
            "results": certificate.results.all(),
            "calculated_results": calculated_results,
            "assumed_resolution": certificate.assumed_resolution,
            "can_edit_uncertainty": request.user.is_lab_head,
        },
    )


@login_required
def save_uncertainty(request, pk):

    certificate = get_object_or_404(
        Certificate.objects.select_related(
            "line_item",
        ).prefetch_related("results"),
        pk=pk,
    )

    if not _can_edit_certificate(request.user, certificate):
        messages.error(
            request,
            "You do not have access to this certificate."
        )
        return redirect("dashboard")

    # Only the Lab Head may modify the uncertainty calculation.
    # Technicians have view-only access to this page.
    if not request.user.is_lab_head:
        messages.error(
            request,
            "Only the Lab Head can modify the uncertainty calculation."
        )
        return redirect("uncertainty",pk=certificate.pk)

    if request.method != "POST":
        return redirect("uncertainty",pk=certificate.pk)

    if _is_certificate_locked(request.user, certificate):
        messages.error(request, f"Certificate {certificate.number} is locked and can't be edited.")
        return redirect("certificate_detail", pk=certificate.pk)

    results = list(
        certificate.results.all().order_by("id")
    )

    saved_count = 0

    for result in results:

        calculation = calculate_uncertainty_for_result(
            result,
            certificate,
        )

        if calculation is None:
            result.uncertainty = ""

        else:
            maximum = calculation["maximum"]

            result.uncertainty = str(
                maximum.quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP
                )
            )

            saved_count += 1

        result.save(
            update_fields=["uncertainty"]
        )

    messages.success(
        request,
        f"Expanded uncertainty values updated successfully."
    )

    return redirect(
        "certificate_detail",
        pk=certificate.pk
    )


@login_required
def export_calculations_excel(request, pk):
    """Download one certificate's calculations as an Excel file."""
    certificate = get_object_or_404(
        Certificate.objects.select_related("job", "line_item"),
        pk=pk,
    )

    if not _can_edit_certificate(request.user, certificate):
        messages.error(request, "You do not have access to this certificate.")
        return redirect("dashboard")

    response = HttpResponse(
        build_calculation_workbook(certificate),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="{calculation_filename(certificate)}"'
    )
    return response

@login_required
def export_certificate_excel(request, pk):

    certificate = get_object_or_404(
        Certificate.objects.select_related(
            "job",
            "line_item",
            "line_item__instrument",
            "line_item__assigned_to",
        ).prefetch_related("results"),
        pk=pk,
    )

    # ---------------------------------------------------------
    # Permission
    # ---------------------------------------------------------

    if not _can_edit_certificate(
        request.user,
        certificate
    ):
        messages.error(
            request,
            "You do not have access to this certificate."
        )

        return redirect("dashboard")

    if certificate.is_draft:
        messages.error(request, f"Certificate {certificate.number} must be sent for approval before it appears in the Excel register.")
        return redirect("certificate_detail", pk=certificate.pk)

    # ---------------------------------------------------------
    # Only completed certificates can be exported
    # ---------------------------------------------------------

    if not certificate.is_complete:

        messages.error(
            request,
            f"Certificate {certificate.number} is not completed yet."
        )

        return redirect(
            "job_detail",
            pk=certificate.job_id
        )

    # ---------------------------------------------------------
    # ADD / UPDATE CERTIFICATE IN THE MASTER EXCEL FILE
    # ---------------------------------------------------------

    try:
        export_certificate_to_excel(certificate)
    except Exception:
        logger.exception("Excel export failed for certificate %s", certificate.number)
        messages.error(request, "Could not write to the Excel register. Close it if it is open and try again.")
        return redirect("job_detail", pk=certificate.job_id)

    # ---------------------------------------------------------
    # DO NOT DOWNLOAD THE FILE
    # Just return to Job Detail
    # ---------------------------------------------------------

    messages.success(
        request,
        f"Certificate {certificate.number} exported to the master calibration register."
    )

    return redirect(
        "job_detail",
        pk=certificate.job_id
    )

@login_required
def notification_open(request, pk):
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=["is_read"])
    return redirect(notification.target_url)

@login_required
def notification_list(request):
    """Full history of the logged-in user's notifications (read and unread)."""
    from django.core.paginator import Paginator
    qs = Notification.objects.filter(recipient=request.user).select_related("certificate", "job")
    page_obj = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "labmanager/notifications.html", {"page_obj": page_obj})

@login_required
@require_POST
def notifications_mark_all_read(request):
    Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    next_url = request.META.get("HTTP_REFERER", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("dashboard")


def _parse_range_text(range_text: str):
    """Convert range text into (Decimal, Decimal)."""
    if not range_text:
        return None, None

    text = (
        range_text
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace(",", ".")
    )
    # Remove unit words
    text = re.sub(r"\b(bar\s*\(?g\)?|barg|bar)\b", "", text, flags=re.I).strip()

    # Two numbers
    m = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:to|/|-)\s*([-+]?\d+(?:\.\d+)?)",
        text, re.I
    )
    if m:
        try:
            return Decimal(m.group(1)), Decimal(m.group(2))
        except Exception:
            return None, None

    # Single number fallback (should rarely be needed now)
    m = re.search(r"([-+]?\d+(?:\.\d+)?)", text)
    if m:
        try:
            val = Decimal(m.group(1))
            return Decimal("0"), val
        except Exception:
            return None, None

    return None, None


@login_required
@require_POST
def scan_instrument(request, pk):
    job = get_object_or_404(Job, pk=pk)

    # Permission check
    if request.user.is_technician:
        if not job.line_items.filter(assigned_to=request.user).exists():
            return JsonResponse({"error": "You do not have access to this job."}, status=403)

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Invalid request."}, status=400)

    url = (body.get("url") or "").strip()
    if not url:
        return JsonResponse({"error": "No QR code / URL received."}, status=400)

    try:
        item = extract(url)
    except ExtractError as e:
        return JsonResponse({"error": str(e)}, status=400)

    details = item.get("details", {})
    lines = item.get("lines", [])
    final_url = item.get("url", url)

    serial = pick_serial(details, final_url, lines)
    range_text = pick_range(details, lines)
    manufacturer = pick_manufacturer(details, lines, final_url)
    accuracy = pick_accuracy(details, lines)

    if not serial:
        return JsonResponse({"error": "Serial number not found on the manufacturer page."}, status=422)
    if not range_text:
        return JsonResponse({"error": "Range not found on the manufacturer page."}, status=422)

    scanned_from, scanned_to = _parse_range_text(range_text)
    if scanned_from is None or scanned_to is None:
        return JsonResponse({
            "error": f"Could not understand the range value: '{range_text}'"
        }, status=422)

    # Get visible line items
    if request.user.is_lab_head:
        line_items = job.line_items.all()
    else:
        line_items = job.line_items.filter(assigned_to=request.user)

    matched_li = None
    for li in line_items:
        if li.range_from is None or li.range_to is None:
            continue
        if li.range_from == scanned_from and li.range_to == scanned_to:
            matched_li = li
            break

    if not matched_li:
        return JsonResponse({
            "error": (
                f"Wrong instrument scanned.\n"
                f"Scanned range: {scanned_from} to {scanned_to}\n"
                f"No matching range found on this job."
            ),
            "scanned": {
                "range": range_text,
                "manufacturer": manufacturer,
                "serial": serial,
                "accuracy": accuracy,
            }
        }, status=409)

    # Fill the first certificate under this line item that still has empty serial
    # Update ALL certificates under the matched line item
    updated_certs = []
    for cert in matched_li.certificates.order_by("number"):
        cert.device_serial = serial[:100]
        cert.device_manufacturer = (manufacturer or "")[:150]
        if accuracy:
            cert.device_accuracy = accuracy[:100]
        cert.save(update_fields=["device_serial", "device_manufacturer", "device_accuracy"])
        updated_certs.append(cert.number)

    if not updated_certs:
        return JsonResponse({
            "success": True,
            "warning": "Range matched, but this instrument has no certificates assigned.",
            "matched_instrument": str(matched_li.instrument),
            "scanned": {
                "range": range_text,
                "manufacturer": manufacturer,
                "serial": serial,
                "accuracy": accuracy,
            }
        })

    return JsonResponse({
        "success": True,
        "message": f"Instrument matched. Updated {len(updated_certs)} certificate(s): {', '.join(updated_certs)}",
        "matched_instrument": str(matched_li.instrument),
        "certificates": updated_certs,
        "scanned": {
            "range": range_text,
            "manufacturer": manufacturer,
            "serial": serial,
            "accuracy": accuracy,
        }
    })


@login_required
@require_POST
def scan_certificate(request, pk):
    """Read a QR page and return device details. No range check, no saving."""
    certificate = get_object_or_404(Certificate.objects.select_related("line_item"), pk=pk)

    if not _can_edit_certificate(request.user, certificate):
        return JsonResponse({"error": "You do not have access to this certificate."}, status=403)
    if _is_certificate_locked(request.user, certificate):
        return JsonResponse({"error": "This certificate is locked."}, status=403)

    try:
        url = (json.loads(request.body or "{}").get("url") or "").strip()
    except ValueError:
        return JsonResponse({"error": "Invalid request."}, status=400)
    if not url:
        return JsonResponse({"error": "No QR code / URL received."}, status=400)

    try:
        item = extract(url)
    except ExtractError as e:
        return JsonResponse({"error": str(e)}, status=400)

    details = item.get("details", {})
    lines = item.get("lines", [])
    final_url = item.get("url", url)

    found = {
        "manufacturer": (pick_manufacturer(details, lines, final_url) or "")[:150],
        "serial": (pick_serial(details, final_url, lines) or "")[:100],
        "accuracy": (pick_accuracy(details, lines) or "")[:100],
    }
    if not any(found.values()):
        return JsonResponse({"error": "No device details found on the manufacturer page."}, status=422)

    return JsonResponse(found)


@login_required
def document_download(request, pk):
    document = get_object_or_404(JobDocument, pk=pk)
    if not document.file or not document.file.storage.exists(document.file.name):
        raise Http404("File not found.")
    name = document.file.name.rsplit("/", 1)[-1]
    # PDFs open in the browser (for printing) unless ?download=1 is used.
    return FileResponse(document.file.open("rb"), filename=name,
                        as_attachment="download" in request.GET or not name.lower().endswith(".pdf"))


@login_required
@user_passes_test(is_lab_head)
def rejected_review_pdf(request, pk):
    review = get_object_or_404(ContractReview, pk=pk, job__isnull=True)
    response = HttpResponse(build_pdf(review), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="Contract_Review_rejected_{pk}.pdf"'
    return response



@login_required
def download_register(request):
    """Send the technician a copy of the register after Send for Approval."""
    request.session.pop("open_register", None)
    try:
        excel_file = get_excel_file()
        return FileResponse(open(excel_file, "rb"), as_attachment=True, filename=excel_file.name)
    except OSError:
        logger.exception("Could not read the Excel register")
        raise Http404("The Excel register could not be read.")