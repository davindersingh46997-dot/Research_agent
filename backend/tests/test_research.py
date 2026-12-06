import unittest
from types import SimpleNamespace

from backend.services.research import (
    build_research_report,
    follow_up_evidence,
    parse_follow_up_queries,
    parse_research_questions,
)


class ResearchServiceTests(unittest.TestCase):
    def test_follow_up_evidence_keeps_only_public_http_sources(self):
        response = (
            '{"results": ['
            '{"title":"Study","url":"https://research.edu/paper","content":"Finding"},'
            '{"title":"Local","url":"http://127.0.0.1/admin","content":"Private"},'
            '{"title":"Script","url":"javascript:alert(1)","content":"Unsafe"}'
            ']}'
        )

        evidence = follow_up_evidence(response)

        self.assertEqual(
            evidence,
            [
                {
                    "title": "Study",
                    "url": "https://research.edu/paper",
                    "snippet": "Finding",
                }
            ],
        )

    def test_research_report_deduplicates_urls_and_scores_independent_sources(self):
        report = build_research_report(
            [
                (
                    "first query",
                    '{"results": ['
                    '{"title":"Official study","url":"https://www.nih.gov/report?utm_source=x",'
                    '"content":"Study details"},'
                    '{"title":"News coverage","url":"https://reuters.com/article",'
                    '"content":"Independent coverage"}'
                    ']}',
                ),
                (
                    "follow-up query",
                    '{"results": ['
                    '{"title":"Same study","url":"https://nih.gov/report",'
                    '"content":"More details"},'
                    '{"title":"Other report","url":"https://example.com/report",'
                    '"content":"Another source"}'
                    ']}',
                ),
            ]
        )

        self.assertEqual(len(report["results"]), 3)
        official = next(
            source for source in report["results"]
            if source["url"].endswith("nih.gov/report?utm_source=x")
        )
        self.assertEqual(
            official["matched_queries"], ["first query", "follow-up query"]
        )
        self.assertEqual(report["independent_domains"], 3)
        self.assertGreater(report["confidence_score"], 0)
        self.assertIn("not an authenticity", report["confidence_note"])

    def test_follow_up_query_parser_deduplicates_and_limits_queries(self):
        response = SimpleNamespace(
            content=(
                '["  official research  ", "official research", '
                '"independent analysis", "third query"]'
            )
        )

        queries = parse_follow_up_queries(response, "original question")

        self.assertEqual(queries, ["official research", "independent analysis"])

    def test_follow_up_query_parser_rejects_malformed_model_output(self):
        with self.assertRaisesRegex(ValueError, "malformed search queries"):
            parse_follow_up_queries(
                SimpleNamespace(content="search query: official research"),
                "original question",
            )

    def test_complex_query_parser_requires_distinct_research_questions(self):
        response = SimpleNamespace(
            content=(
                '["Compare evidence for option A", "Find limitations of option A", '
                '"Compare evidence for option A"]'
            )
        )

        questions = parse_research_questions(
            response, "Compare options A and B and recommend one."
        )

        self.assertEqual(
            questions,
            ["Compare evidence for option A", "Find limitations of option A"],
        )

    def test_complex_query_parser_rejects_too_few_questions(self):
        with self.assertRaisesRegex(ValueError, "two to five"):
            parse_research_questions(
                SimpleNamespace(content='["One research question"]'),
                "A complex question",
            )


if __name__ == "__main__":
    unittest.main()
