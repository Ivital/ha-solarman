"""Pure TOTP vectors and enrollment safety; no database or network."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import mfa


class MFAUnitTests(unittest.TestCase):
    def test_rfc6238_sha1_vectors_and_window(self):
        secret=b"12345678901234567890"
        # RFC 6238 eight-digit vectors truncated to six digits.
        for timestamp,expected in [(59,"287082"),(1111111109,"081804"),
                                   (1111111111,"050471"),(1234567890,"005924"),
                                   (2000000000,"279037"),(20000000000,"353130")]:
            self.assertEqual(mfa.totp(secret,timestamp//30),expected)
            self.assertEqual(mfa.matching_step(secret,expected,timestamp),timestamp//30)
        self.assertIsNone(mfa.matching_step(secret,"abc123",59))
        self.assertIsNone(mfa.matching_step(secret,mfa.totp(secret,20),59))

    def test_policy_and_key_file(self):
        with patch.dict(os.environ,{"RAKURS_ADMIN_MFA_REQUIRED":"0"}):
            self.assertFalse(mfa.required())
        with patch.dict(os.environ,{"RAKURS_ADMIN_MFA_REQUIRED":"1"}):
            self.assertTrue(mfa.required())
        with patch.dict(os.environ,{"RAKURS_ADMIN_MFA_REQUIRED":"typo"}):
            with self.assertRaises(RuntimeError):mfa.required()
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"key"
            file.write_bytes(Fernet.generate_key())
            file.chmod(0o600)
            with patch.dict(os.environ,{"RAKURS_MFA_KEY_FILE":str(file)}):
                self.assertEqual(mfa.cipher().decrypt(mfa.cipher().encrypt(b"fixture")),b"fixture")
                file.chmod(0o644)
                with self.assertRaises(RuntimeError):mfa.cipher()
            link=Path(folder)/"link"
            link.symlink_to(file)
            with patch.dict(os.environ,{"RAKURS_MFA_KEY_FILE":str(link)}):
                with self.assertRaises(RuntimeError):mfa.cipher()

    def test_recovery_digest(self):
        self.assertIsNone(mfa.recovery_digest("123456"))
        self.assertEqual(mfa.recovery_digest("A"*32),mfa.recovery_digest("a"*32))
        self.assertEqual(len(mfa.recovery_digest("a"*32)),64)


if __name__=="__main__":
    unittest.main()
