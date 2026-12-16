from django.conf import settings
from django.contrib import admin
from django.db.models import Q

from .models import (
    AbhaAuth,
    AbhaNumber,
    CareContext,
    CareContextTransaction,
    ConsentArtefact,
    ConsentRequest,
    Transaction,
    HealthFacility,
)


@admin.register(AbhaNumber)
class AbhaNumberAdmin(admin.ModelAdmin):
    list_display = (
        "abha_number",
        "patient",
        "name",
        "mobile",
    )
    search_fields = ("abha_number", "auths__abha_address", "name", "mobile")
    exclude = ("access_token", "refresh_token")

    @admin.action(description="Delete selected ABHA number and consent records")
    def delete_abdm_records(self, request, queryset):
        ConsentArtefact.objects.filter(
            Q(consent_request__abha_auth__abha_number__in=queryset)
            | Q(patient__abha_number__in=queryset)
        ).delete()
        ConsentRequest.objects.filter(abha_auth__abha_number__in=queryset).delete()
        CareContext.objects.filter(abha_auth__abha_number__in=queryset).delete()
        AbhaAuth.objects.filter(abha_number__in=queryset).delete()
        queryset.delete()
        self.message_user(
            request, "Selected ABHA number and consent records have been deleted"
        )

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not settings.IS_PRODUCTION:
            # delete_abdm_records should only be available in non-production environments
            actions["delete_abdm_records"] = self.get_action("delete_abdm_records")
        return actions


@admin.register(AbhaAuth)
class AbhaAuthAdmin(admin.ModelAdmin):
    list_display = (
        "abha_number",
        "health_facility",
        "abha_address",
        "method",
        "created_date",
        "invalidated_at",
    )
    search_fields = ("abha_address", "abha_number__abha_number")
    list_filter = ("method",)

    # an auth records what was presented; it is not edited afterwards
    def has_change_permission(self, request, obj=None):
        return False


class CareContextTransactionInline(admin.TabularInline):
    """The transactions a care context was sent in, or changed by, oldest first."""

    model = CareContextTransaction
    extra = 0
    ordering = ("id",)
    fields = ("transaction", "status", "meta_data", "created_by", "attached_on")
    readonly_fields = fields
    verbose_name = "transaction"
    verbose_name_plural = "transactions"

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("transaction", "transaction__created_by")
        )

    @admin.display(description="status")
    def status(self, obj):
        return obj.transaction.get_status_display()

    @admin.display(description="meta data")
    def meta_data(self, obj):
        return obj.transaction.meta_data

    @admin.display(description="created by")
    def created_by(self, obj):
        return obj.transaction.created_by

    @admin.display(description="attached on")
    def attached_on(self, obj):
        return obj.created_date

    # the trail is written by what changes the ledger, and is not edited
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CareContext)
class CareContextAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "health_facility",
        "abha_address",
        "status",
        "via",
        "legacy",
    )
    search_fields = ("reference", "abha_address", "request_id")
    list_filter = ("status", "via", "legacy")
    raw_id_fields = ("patient", "abha_auth")
    inlines = (CareContextTransactionInline,)


@admin.register(ConsentArtefact)
class ConsentArtefactAdmin(admin.ModelAdmin):
    exclude = ("key_material_private_key",)


admin.site.register(ConsentRequest)
admin.site.register(Transaction)
admin.site.register(HealthFacility)
