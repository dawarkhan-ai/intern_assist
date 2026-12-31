import unittest

from app.automation.application.ai_mapper import _resolve_profile_path, ai_map
from app.automation.application.app_utility import merge
from app.automation.application.rule_mapper import rule_map


class FieldMappingTests(unittest.TestCase):
    def setUp(self):
        self.profile = {
            "personal_information": {"full_name": "Aarav Mehta"},
            "summary": "Computer science student.",
            "skills": ["Python", "SQL", "React"],
            "experience": [{"role": "Software Intern", "company": "Example Labs", "duration": "2024"}],
            "education": [{"degree": "BSc Computer Science", "institution": "Example University", "year": "2024"}],
            "application_answers": {},
        }

    def test_known_fields_and_written_answer(self):
        fields = [{"id": str(i), "label": label, "type": "text", "required": True}
                  for i, label in enumerate(("Most recent job title", "Most recent employer", "University name",
                                             "Degree earned", "Graduation year", "Technical skills",
                                             "Why do you want to work here?"))]
        rules, remaining = rule_map(fields, self.profile)
        self.assertIsNone(remaining)
        self.assertEqual([f["value"] for f in rules["fields"]],
                         ["Software Intern", "Example Labs", "Example University", "BSc Computer Science",
                          "2024", "Python, SQL, React", None])
        self.assertTrue(rules["fields"][-1]["manual_required"])
        self.assertEqual(len(merge(rules)["manual_required_fields"]), 1)

    def test_saved_written_answer(self):
        self.profile["application_answers"]["motivation"] = "My saved answer"
        result, _ = rule_map([{"id": "motivation", "label": "Why do you want to work here?", "type": "textarea"}], self.profile)
        self.assertEqual(result["fields"][0]["value"], "My saved answer")

    def test_bio_and_certification_names(self):
        self.profile["certifications"] = [{"name": "Cloud Certificate"}, {"name": "SQL Certificate"}]
        fields = [{"id": "bio", "label": "Brief professional bio"},
                  {"id": "certs", "label": "Relevant certifications"}]
        result, remaining = rule_map(fields, self.profile)
        self.assertIsNone(remaining)
        self.assertEqual([f["value"] for f in result["fields"]],
                         ["Computer science student.", "Cloud Certificate, SQL Certificate"])

    def test_expected_salary_never_uses_summary(self):
        fields = [{"id": "salary", "label": "Expected salary", "type": "text"}]
        result, remaining = rule_map(fields, self.profile)
        self.assertIsNone(remaining)
        self.assertIsNone(result["fields"][0]["value"])
        self.profile["salary_expectation"] = "50000"
        result, _ = rule_map(fields, self.profile)
        self.assertEqual(result["fields"][0]["value"], "50000")

    def test_open_questions_and_target_roles_do_not_use_profile_summary_or_history(self):
        fields = [{"id": str(i), "label": label, "type": "text"} for i, label in enumerate(
            ("What makes you a good fit?", "Describe your leadership experience", "Job title you are applying for"))]
        result, remaining = rule_map(fields, self.profile)
        self.assertIsNone(remaining)
        self.assertTrue(all(f["value"] is None for f in result["fields"]))

    def test_current_employer_requires_active_role(self):
        fields = [{"id": "employer", "label": "Current employer", "type": "text"}]
        result, remaining = rule_map(fields, self.profile)
        self.assertIsNone(remaining)
        self.assertIsNone(result["fields"][0]["value"])
        self.profile["experience"][0]["duration"] = "2024 - Present"
        result, _ = rule_map(fields, self.profile)
        self.assertEqual(result["fields"][0]["value"], "Example Labs")

    def test_ai_direct_call_uses_known_fields(self):
        result = ai_map({"fields": [{"id": "title", "label": "Most recent job title", "type": "text"},
                                    {"id": "why", "label": "Why do you want to work here?", "type": "textarea"}]}, self.profile)
        self.assertEqual(result["fields"][0]["value"], "Software Intern")
        self.assertIsNone(result["fields"][1]["value"])

    def test_invalid_mapping_types_are_rejected(self):
        self.assertIsNone(_resolve_profile_path("experience[0].role", "direct", self.profile))
        self.assertIsNone(_resolve_profile_path("summary", "array_item", self.profile))
        self.assertEqual(_resolve_profile_path("experience[0].role", "array_item", self.profile), "Software Intern")

    def test_select_must_match_options(self):
        field = {"id": "degree", "label": "Degree", "type": "select",
                 "options": [{"value": "BSC", "label": "BSc Computer Science"}]}
        result, _ = rule_map([field], self.profile)
        self.assertEqual(result["fields"][0]["value"], "BSC")
        field["options"] = [{"value": "MSC", "label": "MSc Mathematics"}]
        result, _ = rule_map([field], self.profile)
        self.assertIsNone(result["fields"][0]["value"])

    def test_summary_falls_back_to_personal_information(self):
        from app.automation.job_details.eligibility_checker import _summarize_candidate

        profile = {
            "personal_information": {"full_name": "Aarav Mehta", "summary": "Backend engineer."},
            "skills": ["Python"],
        }
        result, remaining = rule_map([{"id": "bio", "label": "Professional bio"}], profile)
        self.assertIsNone(remaining)
        self.assertEqual(result["fields"][0]["value"], "Backend engineer.")
        self.assertEqual(_resolve_profile_path("summary", "direct", profile), "Backend engineer.")
        self.assertIn("Summary: Backend engineer.", _summarize_candidate(profile))

    def test_manual_declaration_is_not_forwarded_to_ai(self):
        field = {"id": "sponsorship", "label": "Do you require visa sponsorship?", "type": "text", "required": True}
        rules, remaining = rule_map([field], self.profile)
        self.assertIsNone(remaining)
        self.assertEqual(len(rules["manual_required_fields"]), 1)
        self.assertTrue(rules["fields"][0]["manual_required"])
        self.assertIsNone(rules["fields"][0]["value"])

    def test_apply_action_selectors_escape_quotes_and_backslashes(self):
        from app.automation.application.app_utility import _apply_action_selectors

        selectors = _apply_action_selectors({
            "tag": "button",
            "text": 'Apply to "Acme" \\ HQ',
        })
        self.assertIn('button:has-text("Apply to \\"Acme\\" \\\\ HQ")', selectors)

    def test_ai_map_handles_string_dropdown_options(self):
        field = {
            "id": "email_choice",
            "label": "Email",
            "type": "select",
            "options": ["a@example.com", "b@example.com"],
        }
        profile = {"personal_information": {"email": "a@example.com"}}
        result = ai_map({"fields": [field]}, profile)
        self.assertEqual(result["fields"][0]["value"], "a@example.com")

    def test_phone_and_location_derived_paths(self):
        profile = {
            "personal_information": {
                "phone": "+919876543210",
                "location": "Mumbai, India",
                "years_of_experience": "2",
            },
            "experience": [{"role": "Intern", "company": "Acme", "duration": "2024 - Present"}],
        }
        self.assertEqual(_resolve_profile_path("phone (country code)", "derived", profile), "+91")
        self.assertEqual(_resolve_profile_path("phone (national number)", "derived", profile), "9876543210")
        self.assertEqual(_resolve_profile_path("location (city)", "derived", profile), "Mumbai")
        self.assertEqual(_resolve_profile_path("location (state)", "derived", profile), "Maharashtra")
        self.assertEqual(_resolve_profile_path("location (country)", "derived", profile), "India")
        self.assertEqual(_resolve_profile_path("experience (computed duration)", "derived", profile), "2")
        self.assertIs(_resolve_profile_path("experience[0].end_date (== 'Present')", "derived", profile), True)
        ai_cc = ai_map(
            {"fields": [{"id": "cc", "label": "Phone Country Code", "type": "select", "options": [{"label": "+91", "value": "+91"}]}]},
            profile,
        )
        self.assertEqual(ai_cc["fields"][0]["value"], "+91")

    def test_bool_option_matching_does_not_hit_country_code_no(self):
        from app.automation.application.app_utility import match_option

        self.assertIsNone(match_option([
            {"label": "United States", "value": "US"},
            {"label": "Norway", "value": "NO"},
        ], False))
        self.assertEqual(match_option([
            {"label": "Yes", "value": "1"},
            {"label": "No", "value": "0"},
        ], False)["value"], "0")

    def test_ai_map_converts_bool_to_yes_no_for_text_fields(self):
        import json
        from unittest.mock import patch

        profile = {
            "experience": [{"company": "Acme", "duration": "2024 - Present"}],
        }
        reply = json.dumps({"mappings": [{
            "field_id": "cur",
            "mapping_type": "derived",
            "mapped_profile_field": "experience[0].end_date (== 'Present')",
        }]})
        with patch("app.services.ai_broker.request_inference", return_value=reply):
            result = ai_map(
                {"fields": [{"id": "cur", "label": "Currently work here", "type": "text"}]},
                profile,
                session_id="s1",
            )
        self.assertEqual(result["fields"][0]["value"], "Yes")

    def test_ai_map_rejects_location_as_a_date_value(self):
        import json
        from unittest.mock import patch

        reply = json.dumps({"mappings": [{
            "field_id": "start-date",
            "mapping_type": "derived",
            "mapped_profile_field": "experience[0].company",
        }]})
        profile = {"experience": [{"company": "Bavaria"}]}
        with patch("app.automation.application.ai_mapper.field_intent", return_value=None), \
             patch("app.services.ai_broker.request_inference", return_value=reply):
            result = ai_map(
                {"fields": [{"id": "start-date", "label": "Pick date...", "type": "date", "required": True}]},
                profile,
                session_id="s1",
            )
        self.assertIsNone(result["fields"][0]["value"])
        self.assertTrue(result["fields"][0]["manual_required"])

    def test_ai_map_accepts_iso_date_values(self):
        import json
        from unittest.mock import patch
        reply = json.dumps({"mappings": [{
            "field_id": "start-date",
            "mapping_type": "array_item",
            "mapped_profile_field": "experience[0].start_date",
        }]})
        with patch("app.automation.application.ai_mapper.field_intent", return_value=None), \
             patch("app.services.ai_broker.request_inference", return_value=reply):
            result = ai_map(
                {"fields": [{"id": "start-date", "label": "Start date", "type": "date"}]},
                {"experience": [{"start_date": "2025-01-15"}]},
                session_id="s1",
            )
        self.assertEqual(result["fields"][0]["value"], "2025-01-15")


if __name__ == "__main__":
    unittest.main()
