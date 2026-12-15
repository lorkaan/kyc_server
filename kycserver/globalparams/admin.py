from django.contrib import admin

from .forms import GlobalParameterAdminForm
from .models import BooleanValue, DateTimeValue, FloatValue, GlobalParameter, IntValue, JsonValue, StringValue

'''
@admin.register(GlobalParameter)
class GlobalParameterAdmin(admin.ModelAdmin):
    form = GlobalParameterAdminForm

    list_display = ("name", "type", "is_active", "display_value")
    list_filter = ("type", "is_active")
    search_fields = ("name",)

    def display_value(self, obj):
        try:
            return obj.get_value()
        except Exception:
            return "⚠️ Invalid"
'''
        
admin.site.register(StringValue)
admin.site.register(IntValue)
admin.site.register(JsonValue)
admin.site.register(FloatValue)
admin.site.register(BooleanValue)
admin.site.register(DateTimeValue)
admin.site.register(GlobalParameter)