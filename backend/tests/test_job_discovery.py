import unittest
from unittest.mock import patch

from app.services import job_discovery


class JobDiscoveryTests(unittest.TestCase):
    def test_discover_jobs_interleaves_providers_round_robin(self):
        remotive = [
            {"id": "r1", "title": "Python A", "company_name": "R1", "candidate_required_location": "Remote", "url": "https://r/1"},
            {"id": "r2", "title": "Python B", "company_name": "R2", "candidate_required_location": "Remote", "url": "https://r/2"},
        ]
        arbeitnow = [
            {"slug": "a1", "title": "Python C", "company_name": "A1", "location": "Berlin", "remote": True, "url": "https://a/1"},
            {"slug": "a2", "title": "Python D", "company_name": "A2", "location": "Berlin", "remote": True, "url": "https://a/2"},
        ]
        jobicy = [
            {"id": "j1", "jobTitle": "Python E", "companyName": "J1", "jobGeo": "Remote", "url": "https://j/1"},
            {"id": "j2", "jobTitle": "Python F", "companyName": "J2", "jobGeo": "Remote", "url": "https://j/2"},
        ]

        def fake_fetch(url):
            if "remotive.com" in url:
                return {"jobs": remotive}
            if "arbeitnow.com" in url:
                return {"data": arbeitnow}
            return {"jobs": jobicy}

        with patch.object(job_discovery, "_fetch_json", side_effect=fake_fetch):
            result = job_discovery.discover_jobs("all", query="python", limit=3)

        self.assertEqual(result["total"], 6)
        self.assertEqual(
            [j["provider"] for j in result["jobs"]],
            ["remotive", "arbeitnow", "jobicy"],
        )


if __name__ == "__main__":
    unittest.main()
