import base64

from abdm.utils.cipher import Cipher
from abdm.utils.fidelius import CryptoController, KeyMaterial
from django.test import SimpleTestCase


class CipherTests(SimpleTestCase):
    def pair(self):
        """An HIU key pair and an HIP cipher encrypting to it."""
        hiu = KeyMaterial.generate()
        hip = Cipher(external_public_key=hiu.x509_public_key, external_nonce=hiu.nonce)
        return hiu, hip

    def receiver(self, hiu, hip):
        return Cipher(
            external_public_key=hip.key_to_share,
            external_nonce=hip.internal_nonce,
            internal_private_key=hiu.private_key,
            internal_public_key=hiu.public_key,
            internal_nonce=hiu.nonce,
        )

    def test_round_trip(self):
        hiu, hip = self.pair()
        encrypted = hip.encrypt('{"resourceType": "Bundle"}')

        self.assertEqual(
            self.receiver(hiu, hip).decrypt(encrypted["data"]),
            '{"resourceType": "Bundle"}',
        )

    def test_altered_data_is_rejected(self):
        hiu, hip = self.pair()
        data = bytearray(base64.b64decode(hip.encrypt("record")["data"]))
        data[0] ^= 1

        with self.assertRaises(ValueError):
            self.receiver(hiu, hip).decrypt(base64.b64encode(bytes(data)).decode())

    def test_short_nonce_is_rejected(self):
        hiu = KeyMaterial.generate()
        hip = Cipher(
            external_public_key=hiu.x509_public_key,
            external_nonce=base64.b64encode(b"x").decode(),
        )

        with self.assertRaises(ValueError):
            hip.encrypt("record")

    def test_keys_are_encoded_at_full_width(self):
        for _ in range(50):
            key = KeyMaterial.generate()
            self.assertEqual(len(base64.b64decode(key.public_key)), 65)
            self.assertEqual(len(base64.b64decode(key.private_key)), 32)
            CryptoController.decode_base64_to_public_key(key.x509_public_key)

    def test_malformed_public_key_is_rejected(self):
        with self.assertRaises(ValueError):
            CryptoController.decode_base64_to_public_key(
                base64.b64encode(b"\x00" * 90).decode()
            )
