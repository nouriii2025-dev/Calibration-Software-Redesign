from .models import Notification

def notifications(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    qs = Notification.objects.filter(recipient=user)
    unread = qs.filter(is_read=False)
    return {
        "unread_notification_count": unread.count(),
        # The bell only lists unread items; once opened they drop off the bell
        # but stay available on the "View all notifications" page.
        "recent_notifications": list(unread[:10]),
    }