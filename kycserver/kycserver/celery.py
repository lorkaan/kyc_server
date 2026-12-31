from celery import Celery
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kycserver.settings")

# Unknown if this is needed. It causes populate.retrant errors if kycserver.xxx.yyy is used in import
# But also seems to not work correctly if not used ???
import django
django.setup() 

app = Celery("kycserver")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
