from abdm.models import HealthProfessional
from rest_framework import status

from care.utils.tests.base import CareAPITestBase

URL = "/api/abdm/health_professional/"


class HealthProfessionalApiTests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user(first_name="Ada", last_name="Lovelace")
        self.client.force_authenticate(user=self.user)

    def test_user_can_set_and_update_their_hpr_id(self):
        created = self.client.post(
            URL,
            {"user": str(self.user.external_id), "hp_id": "ada@hpr.abdm"},
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.data)
        self.assertEqual(created.data["hp_id"], "ada@hpr.abdm")

        fetched = self.client.get(f"{URL}{self.user.external_id}/")
        self.assertEqual(fetched.status_code, status.HTTP_200_OK, fetched.data)
        self.assertEqual(fetched.data["hp_id"], "ada@hpr.abdm")

        updated = self.client.patch(
            f"{URL}{self.user.external_id}/",
            {"hp_id": "ada.lovelace@hpr.abdm"},
            format="json",
        )
        self.assertEqual(updated.status_code, status.HTTP_200_OK, updated.data)
        self.assertEqual(
            HealthProfessional.objects.get().hp_id, "ada.lovelace@hpr.abdm"
        )

    def test_missing_row_is_not_found(self):
        response = self.client.get(f"{URL}{self.user.external_id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_hpr_id_is_unique(self):
        other = self.create_user()
        HealthProfessional.objects.create(user=other, hp_id="shared@hpr.abdm")

        response = self.client.post(
            URL,
            {"user": str(self.user.external_id), "hp_id": "shared@hpr.abdm"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        self.assertFalse(
            HealthProfessional.objects.filter(user=self.user).exists()
        )

    def test_blank_hpr_id_is_refused(self):
        response = self.client.post(
            URL,
            {"user": str(self.user.external_id), "hp_id": "  "},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)

    def test_stranger_cannot_set_another_users_hpr_id(self):
        stranger = self.create_user()
        self.client.force_authenticate(user=stranger)

        response = self.client.post(
            URL,
            {"user": str(self.user.external_id), "hp_id": "ada@hpr.abdm"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, response.data)
        self.assertFalse(HealthProfessional.objects.exists())

    def test_facility_colleague_can_set_an_hpr_id(self):
        colleague = self.create_user()
        facility = self.create_facility(self.user)
        organization = self.create_facility_organization(facility)
        role = self.create_role_with_permissions([])
        self.attach_role_facility_organization_user(organization, self.user, role)
        self.attach_role_facility_organization_user(organization, colleague, role)
        self.client.force_authenticate(user=colleague)

        response = self.client.post(
            URL,
            {"user": str(self.user.external_id), "hp_id": "ada@hpr.abdm"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(HealthProfessional.objects.get().hp_id, "ada@hpr.abdm")
