import uuid
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db import models, repository
from app.db.engine import session_scope


class RepositoryProfileTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)

        self.patch_factory = patch(
            "app.db.engine.session_factory", return_value=self.factory
        )
        self.patch_available = patch.object(
            repository, "is_available", return_value=True
        )
        self.patch_factory.start()
        self.patch_available.start()
        self.addCleanup(self.patch_factory.stop)
        self.addCleanup(self.patch_available.stop)
        self.addCleanup(self.engine.dispose)

        with session_scope() as db:
            user = models.User(
                id=uuid.uuid4(),
                email="candidate@example.com",
                hashed_password="hash",
                full_name="Test Candidate",
            )
            db.add(user)
            self.user_id = str(user.id)

    def test_canonical_keys_win_over_stale_aliases_and_city_is_preserved(self):
        stored = repository.store_profile(self.user_id, {
            "personal_information": {
                "full_name": "New Name",
                "name": "Old Name",
                "phone": "+91 99999 00000",
                "phone_number": "+91 11111 00000",
                "location": "Mumbai, Maharashtra, India",
                "city": "Mumbai",
            },
            "summary": "Top-level summary",
            "skills": ["Python", {"name": "SQL"}, 42],
            "education": [{"institution": "Example University"}],
        })
        self.assertIsNotNone(stored)
        self.assertEqual(stored["personal_information"]["full_name"], "New Name")
        self.assertEqual(stored["personal_information"]["name"], "New Name")
        self.assertEqual(stored["personal_information"]["phone"], "+91 99999 00000")
        self.assertEqual(
            stored["personal_information"]["location"], "Mumbai, Maharashtra, India"
        )
        self.assertEqual(stored["personal_information"]["city"], "Mumbai")
        self.assertEqual(stored["summary"], "Top-level summary")
        self.assertEqual(stored["personal_information"]["summary"], "Top-level summary")
        self.assertEqual(stored["skills"], ["Python", "SQL", "42"])
        self.assertEqual(stored["education"][0]["degree"], "")
        self.assertEqual(stored["education"][0]["institution"], "Example University")

    def test_alias_only_payload_still_saves(self):
        stored = repository.store_profile(self.user_id, {
            "personal_information": {
                "name": "Alias Name",
                "phone_number": "1234567890",
            },
        })
        self.assertEqual(stored["personal_information"]["full_name"], "Alias Name")
        self.assertEqual(stored["personal_information"]["phone"], "1234567890")

    def test_profile_without_personal_info_still_creates_row_and_saves_summary(self):
        stored = repository.store_profile(self.user_id, {
            "summary": "Standalone summary",
            "skills": ["FastAPI"],
        })
        self.assertIsNotNone(stored)
        self.assertEqual(stored["summary"], "Standalone summary")
        self.assertEqual(stored["skills"], ["FastAPI"])

    def test_top_level_summary_overrides_case_variant_personal_summary(self):
        stored = repository.store_profile(self.user_id, {
            "personal_information": {"full_name": "Aarav", "Summary": "Old"},
            "summary": "New summary",
        })
        self.assertEqual(stored["summary"], "New summary")
        self.assertEqual(stored["personal_information"]["summary"], "New summary")

    def test_record_evaluation_rejects_bool_matching_score(self):
        repository.record_evaluation(
            self.user_id,
            "sess123",
            "https://example.com/job",
            "qwen3.5:2b-q4_K_M",
            {"eligible": True, "reason": "Good match", "matching_score": True},
        )
        with session_scope() as db:
            row = db.scalar(select(models.AIEvaluation))
            self.assertIsNotNone(row)
            self.assertIsNone(row.matching_score)
            self.assertTrue(row.eligible)


if __name__ == "__main__":
    unittest.main()
