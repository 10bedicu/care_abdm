import json
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from abdm.models.base import Status
from abdm.utils import user as abdm_user
from abdm.utils.user import get_or_create_abdm_user
from django.utils import timezone
from model_bakery import baker

from care.emr.models.file_upload import FileUpload
from care.emr.resources.file_upload.spec import FileCategoryChoices, FileTypeChoices
from care.security.permissions.encounter import EncounterPermissions
from care.utils.tests.base import CareAPITestBase

ENTRIES = [{"content": "{}", "care_context_reference": "v2::encounter::x"}]


class HealthInformationAPITests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        abdm_user.ABDM_USER = None  # cached across tests, rolled back with them
        self.user = self.create_user()
        self.facility = self.create_facility(user=self.user)
        self.organization = self.create_facility_organization(facility=self.facility)
        self.patient = self.create_patient()
        encounter = self.create_encounter(
            self.patient, self.facility, self.organization
        )
        consent_request = baker.make(
            "abdm.ConsentRequest", encounter=encounter, consent_id=uuid4()
        )
        self.artefact = baker.make(
            "abdm.ConsentArtefact",
            consent_request=consent_request,
            status=Status.GRANTED,
            expiry=timezone.now() + timedelta(days=1),
        )
        # as the HIU transfer handler stores a received page
        FileUpload(
            internal_name=f"1 / 1 -- {self.artefact.external_id}.json",
            file_type=FileTypeChoices.patient.value,
            file_category=FileCategoryChoices.unspecified.value,
            associating_id=consent_request.external_id,
            upload_completed=True,
            created_by=get_or_create_abdm_user(),
        ).save(skip_internal_name=True)
        contents = patch(
            "care.emr.utils.file_manager.S3FilesManager.file_contents",
            return_value=("application/json", json.dumps(ENTRIES).encode()),
        )
        contents.start()
        self.addCleanup(contents.stop)

    def get(self, pk):
        self.client.force_authenticate(user=self.user)
        return self.client.get(f"/api/abdm/health_information/{pk}/")

    def grant(self):
        role = self.create_role_with_permissions(
            [EncounterPermissions.can_read_encounter_clinical_data.name]
        )
        self.attach_role_facility_organization_user(
            self.facility.default_internal_organization, self.user, role
        )

    def test_user_without_access_to_the_encounter_gets_nothing(self):
        self.assertEqual(self.get(self.artefact.external_id).status_code, 404)

    def test_partial_id_matches_nothing(self):
        self.grant()
        self.assertEqual(self.get(str(self.artefact.external_id)[-1]).status_code, 404)

    def test_user_with_access_reads_the_records(self):
        self.grant()
        response = self.get(self.artefact.external_id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data"], ENTRIES)

    def test_expired_consent_is_not_served(self):
        self.grant()
        self.artefact.expiry = timezone.now() - timedelta(minutes=1)
        self.artefact.save()

        self.assertEqual(self.get(self.artefact.external_id).status_code, 404)
