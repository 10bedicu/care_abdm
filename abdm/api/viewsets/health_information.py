import json
import logging
from functools import reduce
from operator import or_
from uuid import UUID

from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from abdm.models import Transaction, TransactionType
from abdm.models.base import Status
from abdm.models.consent import ConsentArtefact, ConsentRequest
from abdm.settings import plugin_settings as settings
from care.emr.models.file_upload import FileUpload
from care.emr.resources.file_upload.spec import FileCategoryChoices, FileTypeChoices
from care.security.authorization import AuthorizationController
from care.utils.time_util import care_now

logger = logging.getLogger(__name__)


def not_found():
    return Response(
        {"detail": "No Health Information found for the given id"},
        status=status.HTTP_404_NOT_FOUND,
    )


def _consent_artefacts(pk):
    """The artefacts a consent artefact or consent request id stands for."""
    try:
        pk = UUID(str(pk))
    except ValueError:
        return None, []

    artefact = (
        ConsentArtefact.objects.filter(external_id=pk)
        .select_related("consent_request__encounter")
        .first()
    )
    if artefact:
        return artefact.consent_request, [artefact]

    consent_request = (
        ConsentRequest.objects.filter(external_id=pk).select_related("encounter").first()
    )
    if not consent_request:
        return None, []
    return consent_request, list(consent_request.consent_artefacts.all())


@extend_schema(tags=["ABDM: Health Information"])
class HealthInformationViewSet(GenericViewSet):
    permission_classes = (IsAuthenticated,)

    def retrieve(self, request, pk):
        consent_request, artefacts = _consent_artefacts(pk)
        encounter = consent_request.encounter if consent_request else None

        if not encounter or not AuthorizationController.call(
            "can_view_encounter_clinical_data", request.user, encounter
        ):
            return not_found()

        now = care_now()
        live = [
            artefact
            for artefact in artefacts
            if artefact.status == Status.GRANTED
            and (not artefact.expiry or artefact.expiry > now)
        ]
        if artefacts and not live:
            closed = artefacts[0]
            return Response(
                {
                    "is_archived": True,
                    "archived_reason": closed.status,
                    "detail": "The consent for this health information has expired or been revoked",
                },
                status=status.HTTP_404_NOT_FOUND,
            )
        if not live:
            return not_found()

        files = FileUpload.objects.filter(
            reduce(
                or_,
                (
                    Q(internal_name__endswith=f"-- {artefact.external_id}.json")
                    for artefact in live
                ),
            ),
            file_type=FileTypeChoices.patient.value,
            file_category=FileCategoryChoices.unspecified.value,
            upload_completed=True,
            is_archived=False,
            created_by__username=settings.ABDM_USERNAME,
        ).order_by("created_date")

        contents = []
        for file in files:
            _, content = file.files_manager.file_contents(file)
            contents.extend(json.loads(content))

        if not contents:
            return not_found()

        Transaction.objects.create(
            reference_id=pk,  # consent_arefact.external_id | consent_request.external_id
            type=TransactionType.ACCESS_DATA,
            created_by=request.user,
        )

        return Response({"data": contents}, status=status.HTTP_200_OK)
