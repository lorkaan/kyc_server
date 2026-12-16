from django.apps import AppConfig


class StoredqueryConfig(AppConfig):
    name = 'storedquery'

    def ready(self):
        import storedquery.register_serializers