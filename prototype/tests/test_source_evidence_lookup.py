from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from copy import deepcopy
import hashlib
from unittest import TestCase

from reqpilotx.application.agent_workflow.source_item_analysis import validate_knowledge_catalog
from reqpilotx.application.agent_workflow.source_requirement_baseline import canonical_json_sha256
from reqpilotx_server.application.agent_workflow.source_evidence_lookup import lookup_source_evidence


def _fact(fact_id, document_id, text, *, version="R1", applicability="AX-12", authority="TEST_LAB"):
    return {
        "fact_id": fact_id,
        "document_id": document_id,
        "document_name": "standby-result.txt",
        "document_version": version,
        "source_sha256": hashlib.sha256(document_id.encode()).hexdigest(),
        "source_ref": {"format": "txt", "start_offset": 0, "end_offset": len(text)},
        "text": text,
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "role": "PRODUCT_EVIDENCE",
        "claim_role": "TEST_RESULT",
        "authority": authority,
        "authority_verified": authority != "UNKNOWN",
        "eligible": True,
        "applicability": applicability,
    }


def _catalog(*facts, documents=()):
    payload = {
        "schema_version": "project-knowledge-facts/v1",
        "project_id": "project",
        "knowledge_base_version": 8,
        "evidence_catalog": {fact["fact_id"]: fact for fact in facts},
        "documents": list(documents),
    }
    return validate_knowledge_catalog({
        **payload, "catalog_sha256": canonical_json_sha256(payload),
    })


class SourceEvidenceLookupTests(TestCase):
    def test_quote_uses_one_bounded_relevant_passage_and_retains_exact_offsets(self):
        statement = "At 12 V the unit's standby current was 6 mA."
        text = "Unrelated production notes.\n" * 40 + statement + "\n" + "Packaging notes.\n" * 40
        fact = _fact("fact-a", "report-a", text)
        fact["table"] = {"cells": ["out of the requested passage"] * 500}
        catalog = _catalog(fact)
        before = deepcopy(catalog)

        result = lookup_source_evidence(catalog, query="standby current 12 V")
        self.assertEqual(result["catalog_sha256"], catalog["catalog_sha256"])
        self.assertEqual(result["knowledge_base_version"], 8)
        self.assertEqual(result["matched_fact_count"], 1)
        match = result["matches"][0]
        self.assertEqual(match["fact_id"], "fact-a")
        self.assertTrue(match["quote_is_excerpt"])
        self.assertLessEqual(len(match["quote"]), 480)
        self.assertGreater(match["quote_start_offset"], 0)
        self.assertIn(statement, match["quote"])
        self.assertEqual(text[match["quote_start_offset"]:match["quote_end_offset"]], match["quote"])
        self.assertEqual(match["source_sha256"], fact["source_sha256"])
        self.assertEqual(match["source_ref"], fact["source_ref"])
        self.assertEqual(match["authority"], "TEST_LAB")
        self.assertNotIn("table", match)
        self.assertEqual(catalog, before)

    def test_explicit_document_version_and_variant_filters_are_all_applied(self):
        catalog = _catalog(
            _fact("expected", "report-a", "Standby current was 6 mA.", applicability="型号 ＡＸ－１２，低温工况"),
            _fact("other-variant", "report-b", "Standby current was 6 mA.", applicability="型号 AX-123，低温工况"),
            _fact("other-version", "report-c", "Standby current was 8 mA.", version="R2", applicability="型号 AX-12，低温工况"),
            _fact("unknown-scope", "report-d", "Standby current was 5 mA.", applicability="UNKNOWN"),
        )

        result = lookup_source_evidence(catalog, query="standby current", document_version="r1",
                                        applicability_terms=["AX-12", "低温"])
        self.assertEqual([item["fact_id"] for item in result["matches"]], ["expected"])
        result = lookup_source_evidence(catalog, query="standby current", document_ids=["report-c"])
        self.assertEqual([item["fact_id"] for item in result["matches"]], ["other-version"])
        self.assertEqual(lookup_source_evidence(catalog, query="standby current", document_ids=[])["matches"], [])
        with self.assertRaisesRegex(ValueError, "outside this task's frozen catalog"):
            lookup_source_evidence(catalog, query="standby current", document_ids=["other-project"])

    def test_different_results_and_authorities_remain_available_for_comparison(self):
        catalog = _catalog(
            _fact("result-a", "report-a", "At 25 C standby current was 6 mA."),
            _fact("result-b", "report-b", "At 25 C standby current was 14 mA.", version="R2"),
            _fact("reference", "report-c", "At 25 C standby current was 8 mA.", applicability="AX-20", authority="UNKNOWN"),
            _fact("not-a-match", "report-d", "This packaging is made of cardboard."),
            documents=({"id": "superseded-report", "eligible": False},),
        )

        result = lookup_source_evidence(catalog, query="standby current at 25 C")
        self.assertEqual(result["matched_fact_count"], 3)
        self.assertEqual([item["fact_id"] for item in result["matches"]], ["result-a", "result-b", "reference"])
        self.assertTrue(result["matches"][0]["authority_verified"])
        self.assertFalse(result["matches"][2]["authority_verified"])
        self.assertNotIn("decision", result["matches"][1])
        self.assertEqual(result["review_signals"], [
            "COMPARE_MATCHING_DOCUMENTS", "MULTIPLE_REGISTERED_VERSIONS", "DIFFERENT_REGISTERED_APPLICABILITY",
        ])
        limited = lookup_source_evidence(catalog, query="standby current at 25 C", limit=1)
        self.assertEqual(len(limited["matches"]), 1)
        self.assertEqual(limited["matched_fact_count"], 3)
        self.assertIn("MORE_MATCHES_THAN_RETURNED", limited["review_signals"])
        self.assertEqual(lookup_source_evidence(catalog, query="standby current",
            document_ids=["superseded-report"])["matches"], [])

    def test_chinese_phrases_and_complete_model_identifiers_match_exactly(self):
        catalog = _catalog(
            _fact("short", "report-a", "型号AX-12，开启响应时间为24 ms。"),
            _fact("long", "report-b", "型号AX-123，开启响应时间为27 ms。"),
        )
        matches = lookup_source_evidence(catalog, query="ＡＸ－１２")["matches"]
        self.assertEqual([item["fact_id"] for item in matches], ["short"])
        matches = lookup_source_evidence(catalog, query="开启响应时间")["matches"]
        self.assertEqual([item["fact_id"] for item in matches], ["short", "long"])

    def test_empty_queries_and_invalid_limits_are_rejected(self):
        for query, limit in [("", 1), ("!?\n", 1), ("x" * 513, 1), ("standby", 21), ("standby", True)]:
            with self.subTest(query=query, limit=limit), self.assertRaises(ValueError):
                lookup_source_evidence(_catalog(), query=query, limit=limit)
