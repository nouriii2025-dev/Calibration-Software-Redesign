from django import forms
from django.db import models
from django.contrib.auth.forms import UserCreationForm
from django.forms import inlineformset_factory
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet
from .models import *
from decimal import Decimal

from .reference_standards import (
    REFERENCE_STANDARD_CHOICES,
    find_standard_by_values,
    get_standard,
    range_decimal,
)

class SignUpForm(UserCreationForm):
    role = forms.ChoiceField(choices=User.Role.choices)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "role", "password1", "password2"]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = self.cleaned_data["role"]
        user.first_name = self.cleaned_data.get("first_name", "")
        user.last_name = self.cleaned_data.get("last_name", "")
        if commit:
            user.save()
        return user


class JobForm(forms.ModelForm):

    scope_of_work = forms.ChoiceField(
        label="Scope of Work",
        choices=SCOPE_OF_WORK_CHOICES,
        initial="Calibration",
        required=False,
    )

    class Meta:
        model = Job

        fields = [
            "scope_of_work",
            "customer_name",
            "customer_address",
            "telephone_number",
            "fax_number",
            "location",
            "po_number",
            "quantity",
            "instruments",
            "committed_date",
        ]

        widgets = {
            "customer_address": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "Customer address"
                }
            ),

            "telephone_number": forms.TextInput(
                attrs={
                    "placeholder": "Telephone number"
                }
            ),

            "fax_number": forms.TextInput(
                attrs={
                    "placeholder": "Fax number"
                }
            ),

            "location": forms.Select(),

            "committed_date": forms.DateInput(
                attrs={
                    "type": "date"
                }
            ),
            "instruments": forms.CheckboxSelectMultiple(),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = self.instance.scope_of_work
        match = {v.lower(): v for v, _ in SCOPE_OF_WORK_CHOICES}.get(current.lower())
        if self.instance.pk and match:
            self.initial["scope_of_work"] = match
        elif self.instance.pk:
            self.fields["scope_of_work"].choices = (
                [(current, current or "---------")] + SCOPE_OF_WORK_CHOICES
            )
        qs = Instrument.objects.filter(is_active=True)
        if self.instance and self.instance.pk:
            qs = Instrument.objects.filter(
                models.Q(is_active=True)
                | models.Q(pk__in=self.instance.instruments.values_list("pk", flat=True))
            )
        field = self.fields["instruments"]
        field.queryset = qs.order_by("name")
        field.label = "Instrument Type"
        field.required = not (
            self.instance
            and self.instance.pk
            and not self.instance.instruments.exists()
        )


class JobLineItemForm(forms.ModelForm):
    class Meta:
        model = JobLineItem

        fields = [
            "instrument",
            "model",
            "range_from",
            "range_to",
            "calibration_range_from",
            "calibration_range_to",
            "unit",
            "quantity",
            "assigned_to",
            "calibration_points",
            "calibration_validity_value",
            "calibration_validity_unit",
            "reference_procedure",
            "calibration_traceability",
            "pressure_media",
        ]

        widgets = {
            "range_from": forms.NumberInput(attrs={
                "placeholder": "From",
                "step": "any",
            }),

            "range_to": forms.NumberInput(attrs={
                "placeholder": "To",
                "step": "any",
            }),

            "calibration_range_from": forms.NumberInput(attrs={
                "placeholder": "From",
                "step": "any",
            }),

            "calibration_range_to": forms.NumberInput(attrs={
                "placeholder": "To",
                "step": "any",
            }),

            "calibration_validity_value": forms.NumberInput(attrs={
                "min": "1",
                "step": "1",
                "value":"1"
            }),

            "calibration_validity_unit": forms.Select(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["instrument"].queryset = (
            Instrument.objects.filter(is_active=True)
        )

        self.fields["assigned_to"].queryset = (
            User.objects.filter(role=User.Role.TECHNICIAN)
        )

        # Reference Procedure options come from Master Data > Document No.
        numbers = {
            n.strip()
            for n in MasterData.objects.values_list("document_number", flat=True)
        }
        numbers.add(DEFAULT_REFERENCE_PROCEDURE)
        numbers.update(INSTRUMENT_REFERENCE_PROCEDURES.values())
        # Keep an older saved value selectable
        numbers.add(self.instance.reference_procedure)
        numbers.discard("")

        self.fields["reference_procedure"] = forms.ChoiceField(
            label="Reference Procedure",
            choices=[("", "Select")] + [(n, n) for n in sorted(numbers)],
            required=False,
        )
        if not self.instance.pk:
            self.initial["reference_procedure"] = DEFAULT_REFERENCE_PROCEDURE

        self.fields["pressure_media"].required = True
        self.fields["pressure_media"].choices = (
            [("", "Select")] + list(PRESSURE_MEDIA_CHOICES)
        )

        for f in self.fields.values():
            f.widget.attrs.setdefault("class", "form-control")



class BaseJobLineItemFormSet(BaseInlineFormSet):

    def clean(self):

        super().clean()

        if any(self.errors):
            return

        total_quantity = 0

        for form in self.forms:

            if not form.cleaned_data:
                continue

            if form.cleaned_data.get("DELETE"):
                continue

            quantity = form.cleaned_data.get("quantity") or 0

            total_quantity += quantity

        if self.instance and self.instance.quantity:

            if total_quantity != self.instance.quantity:

                raise ValidationError(
                    f"The total instrument quantity "
                    f"({total_quantity}) must equal the job "
                    f"quantity ({self.instance.quantity})."
                )


JobLineItemFormSet = inlineformset_factory(
    Job,
    JobLineItem,
    form=JobLineItemForm,
    formset=BaseJobLineItemFormSet,
    extra=0,
    can_delete=True,
)



class JobDocumentForm(forms.ModelForm):
    class Meta:
        model = JobDocument
        fields = ["name", "file"]
        widgets = {"name": forms.TextInput(attrs={"placeholder": "Document name"})}


JobDocumentFormSet = inlineformset_factory(
    Job,
    JobDocument,
    form=JobDocumentForm,
    extra=0,
    can_delete=True,
)


class CertificateForm(forms.ModelForm):
    certificate_number = forms.CharField(
        label="Certificate No.",
        required=False,
        disabled=True,
    )

    reference_instrument_identification = forms.ChoiceField(
        label="Reference Instrument Range",
        choices=[("", "— Select reference instrument —")]
        + REFERENCE_STANDARD_CHOICES,
        required=False,
    )

    device_ratio = forms.CharField(
        label="Ratio",
        required=False,
        max_length=30,
        widget=forms.TextInput(attrs={
            "placeholder": "e.g. 1/3 or 0.5",
            "autocomplete": "off",
        }),
    )

    uuc_unit = forms.ChoiceField(
        choices=[
            ("bar", "bar"),
            ("psi", "psi"),
            ("kPa", "kPa"),
            ("MPa", "MPa"),
            ("kg/cm2", "kg/cm2"),
        ],
        required=False,
    )

    # Read-only: calculated from Lab Temperature Start / End on save.
    temperature_variation = forms.CharField(
        label="Temperature Difference",
        required=False,
        disabled=True,
        widget=forms.TextInput(attrs={"readonly": "readonly"}),
    )

    pressure_media = forms.ChoiceField(
        choices=[
            ("Pneumatic", "Pneumatic"),
            ("Hydraulic", "Hydraulic"),
        ],
        required=False,
        disabled=True,
    )

    # Choices are filled in __init__ so the list is rebuilt from the database
    # on every request and new users appear automatically.
    calibrated_by = forms.ChoiceField(
        label="Calibrated By",
        required=False,
        choices=[],
    )

    class Meta:
        model = Certificate
        fields = [
            "device_serial",
            "device_manufacturer",
            "device_tag_number",
            "device_resolution",
            "device_accuracy",
            "device_accuracy_unit",
            "device_ratio",
            "reference_instrument_identification",
            "reference_instrument_range",
            "uuc_full_scale",
            "uuc_unit",
            "pressure_media",
            "working_standard_name",
            "working_standard_serial",
            "working_standard_certificate_no",
            "lab_temperature_start",
            "lab_temperature_end",
            "lab_humidity",
            "ambient_pressure",
            "reference_procedure",
            "temperature_variation",
            "instrument_received_good",
            "instrument_adjusted",
            "no_adjustment",
            "calibration_date",
            "re_calibration_date",
            "issue_date",
            "calibrated_by",
            "approved_signatory",
        ]
        widgets = {
            "condition_notes": forms.Textarea(attrs={"rows": 2}),
            "calibration_date": forms.DateInput(attrs={"type": "date"}),
            "re_calibration_date" : forms.DateInput(attrs={"type": "date"}),
            "issue_date": forms.DateInput(attrs={"type": "date"}),
            "reference_instrument_range": forms.NumberInput(
                attrs={"step": "any", "readonly": "readonly", "class": "calculated-field"}
            ),
            "working_standard_name": forms.TextInput(
                attrs={"readonly": "readonly", "class": "calculated-field"}
            ),
            "working_standard_serial": forms.TextInput(
                attrs={"readonly": "readonly", "class": "calculated-field"}
            ),
            "working_standard_certificate_no": forms.TextInput(
                attrs={"readonly": "readonly", "class": "calculated-field"}
            ),
            "uuc_full_scale": forms.NumberInput(
                attrs={"step": "any"}
            ),
            "lab_temperature_start": forms.NumberInput(
                attrs={"step": "0.1", "placeholder": "Start"}
            ),
            "lab_temperature_end": forms.NumberInput(
                attrs={"step": "0.1", "placeholder": "End"}
            ),
        }

    MAX_LAB_TEMPERATURE_DIFFERENCE = Decimal("1")

    def clean(self):
        cleaned = super().clean()

        start = cleaned.get("lab_temperature_start")
        end = cleaned.get("lab_temperature_end")

        if (start is None) != (end is None):
            missing = (
                "lab_temperature_end" if end is None
                else "lab_temperature_start"
            )
            if missing not in self.errors:
                self.add_error(
                    missing,
                    "Enter both the Start and End lab temperature."
                )
        elif start is None and end is None:
            # Both cleared: drop the derived mean too (only when it came
            # from a previous Start/End pair, never a legacy value).
            if (
                self.initial.get("lab_temperature_start") is not None
                or self.initial.get("lab_temperature_end") is not None
            ):
                self.instance.lab_temperature = ""
                cleaned["temperature_variation"] = ""   
        else:
            if abs(end - start) > self.MAX_LAB_TEMPERATURE_DIFFERENCE:
                message = (
                    "Start and End lab temperature must be within ±1 °C "
                    "of each other."
                )
                self.add_error("lab_temperature_start", message)
                self.add_error("lab_temperature_end", message)
        standard = get_standard(cleaned.get("reference_instrument_identification"))
        if standard:
            cleaned["working_standard_name"] = standard["name"]
            cleaned["working_standard_serial"] = standard["serial"]
            cleaned["working_standard_certificate_no"] = standard["certificate"]
            cleaned["reference_instrument_range"] = range_decimal(standard)

        return cleaned

    def clean_device_ratio(self):
        value = (self.cleaned_data.get("device_ratio") or "").replace(" ", "")

        if not value:
            return None

        if parse_ratio(value) is None:
            raise ValidationError(
                "Enter a positive fraction (e.g. 1/3) or decimal (e.g. 0.5)."
            )

        return value


    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)

        self._setup_calibrated_by(user)

        if self.instance and self.instance.pk:
            self.fields["certificate_number"].initial = self.instance.number
            if not self.instance.reference_instrument_identification:
                legacy = find_standard_by_values(
                    self.instance.working_standard_serial,
                    self.instance.working_standard_certificate_no,
                )
                if legacy:
                    self.initial["reference_instrument_identification"] = (
                        legacy["identification"]
                    )

            if (
                not self.instance.reference_procedure
                and self.instance.line_item
            ):
                self.fields["reference_procedure"].initial = (
                    self.instance.line_item.reference_procedure
                )

    def _setup_calibrated_by(self, user):
        """Populate the Calibrated By dropdown with every active user and
        default it to the logged-in user when nothing has been saved yet."""
        names = sorted(
            {str(u) for u in User.objects.filter(is_active=True)},
            key=str.lower,
        )

        # Keep a previously saved value selectable even if that user was
        # later deactivated/renamed, or it was typed as free text before.
        saved = (self.instance.calibrated_by or "").strip() if self.instance else ""
        if saved and saved not in names:
            names.append(saved)

        self.fields["calibrated_by"].choices = (
            [("", "— Select user —")] + [(n, n) for n in names]
        )

        if not saved and user is not None and getattr(user, "is_authenticated", False):
            self.initial["calibrated_by"] = str(user)


class CalibrationResultForm(forms.ModelForm):
    class Meta:
        model = CalibrationResult

        fields = [
            "applied_value",
            "upward_reading",
            "downward_reading",
            "mean_value",
            "deviation",
            "uncertainty",
            "remarks",
        ]
        widgets = {
            "mean_value": forms.NumberInput(
                attrs={
                    "readonly": "readonly",
                    "class": "calculated-field",
                }
            ),
            "deviation": forms.NumberInput(
                attrs={
                    "readonly": "readonly",
                    "class": "calculated-field",
                }
            ),
            "uncertainty": forms.TextInput(
                attrs={"readonly": "readonly", "class": "calculated-field"}
            ),
        }

def get_calibration_result_formset(certificate):
    """
    Create a calibration result formset.

    On a new certificate, create rows according to calibration_points.
    After results are saved, do not automatically create additional rows.
    Additional rows must be added explicitly using the Add Result Row button.
    """

    calibration_points = 1

    if certificate.line_item:
        calibration_points = certificate.line_item.calibration_points or 1

    existing_results = certificate.results.count()

    # Only create the remaining required rows.
    # Once the required rows exist, no automatic extra rows are created.
    extra_rows = max(calibration_points - existing_results, 0)

    return inlineformset_factory(
        Certificate,
        CalibrationResult,
        form=CalibrationResultForm,
        extra=extra_rows,
        can_delete=True,
    )



class InstrumentForm(forms.ModelForm):
    class Meta:
        model = Instrument
        # is_active is intentionally excluded: new instruments are active by
        # default (model default) and are deactivated later via the toggle
        # button, not through this add form.
        fields = ["name", "default_model", "default_range"]


class TechnicianForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, required=True)

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "password"]

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = User.Role.TECHNICIAN
        user.set_password(self.cleaned_data["password"])
        if commit:
            user.save()
        return user


class MasterDataForm(forms.ModelForm):
    MAX_PDF_MB = 15

    class Meta:
        model = MasterData
        fields = [
            "document_description", "document_number", "revision_number",
            "revision_date", "custodian", "reviewed_date", "due_date",
            "reviewed_by", "status", "storage_mode_location",
            "retention_period", "next_revision_timeframe",
            "next_revision_date", "pdf_document",
        ]
        widgets = {
            "document_description": forms.TextInput(),
            "document_number": forms.TextInput(),
            "revision_number": forms.TextInput(),
            "revision_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "reviewed_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "reviewed_by": forms.TextInput(),
            "storage_mode_location": forms.TextInput(attrs={"placeholder": "e.g. Hard copy - QA cabinet / Soft copy - server"}),
            "retention_period": forms.TextInput(attrs={"placeholder": "e.g. 5 years"}),
            "next_revision_timeframe": forms.TextInput(attrs={"placeholder": "e.g. 1 year"}),
            "next_revision_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "pdf_document": forms.FileInput(attrs={
                "accept": "application/pdf,.pdf", "class": "md-file-input",
            }),
        }

    def clean_pdf_document(self):
        f = self.cleaned_data.get("pdf_document")
        if not f:
            return f
        if not f.name.lower().endswith(".pdf"):
            raise ValidationError("Only PDF files are allowed.")
        if f.size > self.MAX_PDF_MB * 1024 * 1024:
            raise ValidationError(f"PDF must be smaller than {self.MAX_PDF_MB} MB.")
        head = f.read(5)
        f.seek(0)
        if head != b"%PDF-":
            raise ValidationError("This file does not look like a valid PDF.")
        return f