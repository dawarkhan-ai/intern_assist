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

    def test_discovery_ranks_title_level_match_above_description_mention(self):
        remotive = [
            {
                "id": "description-only",
                "title": "Senior Software Engineer",
                "company_name": "Example A",
                "candidate_required_location": "Remote",
                "description": "Our team works with software engineer interns.",
                "url": "https://r/description-only",
            },
            {
                "id": "title-match",
                "title": "Software Engineer Internship",
                "company_name": "Example B",
                "candidate_required_location": "Remote",
                "description": "Build software with our engineering team.",
                "url": "https://r/title-match",
            },
            {
                "id": "metadata-match",
                "title": "Engineering Associate",
                "company_name": "Software Engineer Intern Program",
                "candidate_required_location": "Remote",
                "description": "Join our team.",
                "url": "https://r/metadata-match",
            },
        ]

        with patch.object(job_discovery, "_fetch_json", return_value={"jobs": remotive}):
            result = job_discovery.discover_jobs(
                "remotive", query="software engineer intern", limit=10
            )

        self.assertEqual(
            [job["id"] for job in result["jobs"]],
            ["title-match", "metadata-match", "description-only"],
        )
        self.assertTrue(all("_relevance_score" not in job for job in result["jobs"]))

    def test_relevance_ranking_does_not_change_location_filter(self):
        jobs = [
            {
                "id": "remote",
                "title": "Python Intern",
                "company_name": "Example",
                "candidate_required_location": "Remote",
                "url": "https://r/remote",
            },
            {
                "id": "berlin",
                "title": "Python Intern",
                "company_name": "Example",
                "candidate_required_location": "Berlin",
                "url": "https://r/berlin",
            },
        ]

        with patch.object(job_discovery, "_fetch_json", return_value={"jobs": jobs}):
            result = job_discovery.discover_jobs(
                "remotive", query="python intern", location="berlin", limit=10
            )

        self.assertEqual([job["id"] for job in result["jobs"]], ["berlin"])


if __name__ == "__main__":
    unittest.main()
