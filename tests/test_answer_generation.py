"""Local answer boundaries: no provider calls or company text in these fixtures."""

import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from gsme_rag.generation.answers import (
    AnswerCache, AnswerProviderUnavailable, AnswerSettings, CommandAnswers, InvalidAnswer,
    OllamaAnswers, generate_answer, require_answer_permission)
from gsme_rag.storage.admin import create_admin_app
from gsme_rag.storage.config import Settings


def report():
    return {"reranking_status": "completed", "synthetic": False, "results": [{
        "context_complete": True, "context_parts": [{"version_id": "v1", "chunk_id": "c1",
        "text": "The synthetic contact is Example Team.", "source_file": "synthetic.docx",
        "source_sha256": "a" * 64, "page_start": 1, "page_end": 1}]}]}


def answer():
    return {"status": "answered", "claims": [{"text": "Contact Example Team.", "supports": [{
        "source_id": "E1", "quote": "The synthetic contact is Example Team."}]}]}


def provider(name, value=None, error=None):
    result = Mock(name=name)
    result.name, result.model = name, name + "-test"
    result.generate.side_effect = error
    result.generate.return_value = json.dumps(answer() if value is None else value)
    return result


class AnswerTests(TestCase):
    def test_gemini_fallback_on_hosted_primary_outage(self):
        settings = AnswerSettings(local_fallback=False, fallback_provider="gemini", gemini_model="gemini-test")
        primary = provider("cohere", error=AnswerProviderUnavailable("quota"))
        fallback = provider("gemini")
        with patch("gsme_rag.generation.gemini.GeminiAnswers", return_value=fallback):
            result = generate_answer("Who?", report(), lambda _: True, settings=settings, primary=primary)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["provider"], "gemini")
        self.assertTrue(result["fallback_used"])
        fallback.generate.assert_called_once()

    def test_gemini_fallback_does_not_retry_insufficient_or_invalid_answers(self):
        settings = AnswerSettings(local_fallback=False, fallback_provider="gemini")
        for value in ({"status":"insufficient_evidence", "claims":[]}, {"status":"answered", "claims":[]}):
            with self.subTest(value=value):
                fallback = provider("gemini")
                generate_answer("Who?", report(), lambda _: True, settings=settings,
                                primary=provider("cohere", value), fallback=fallback)
                fallback.generate.assert_not_called()

    def test_render_disables_ollama_for_search_and_answer_fallback_by_default(self):
        from gsme_rag.generation.answers import local_fallback_enabled
        from gsme_rag.hosted.app import local_search_error
        with patch.dict(os.environ,{"RENDER":"true"},clear=True):
            self.assertFalse(local_fallback_enabled())
            settings = AnswerSettings.from_env()
            self.assertFalse(settings.local_fallback)
            self.assertNotIn("ollama serve",local_search_error("local_ollama_offline"))
            primary = provider("cohere",error=AnswerProviderUnavailable("provider outage"))
            fallback = provider("ollama")
            result = generate_answer("Who?",report(),lambda _:True,settings=settings,primary=primary,fallback=fallback)
            self.assertEqual(result["status"],"provider_unavailable")
            fallback.generate.assert_not_called()
        with patch.dict(os.environ,{},clear=True):
            self.assertTrue(local_fallback_enabled())
        with patch.dict(os.environ,{"RENDER":"true","GSME_LOCAL_OUTAGE_FALLBACK":"yes"},clear=True):
            self.assertTrue(local_fallback_enabled())

    def test_retrieval_outage_goes_directly_to_ollama_and_keeps_evidence_checks(self):
        context = report()
        context["fallback_used"] = True
        primary, fallback = provider("cohere"), provider("ollama")
        result = generate_answer("Who?", context, lambda _: True, primary=primary, fallback=fallback)
        primary.generate.assert_not_called()
        fallback.generate.assert_called_once()
        self.assertEqual(result["status"], "answered")
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["provider"], "ollama")
        result = generate_answer("Who?", context, lambda _: False, primary=primary, fallback=fallback)
        self.assertEqual(result["status"], "evidence_changed")
        self.assertEqual(fallback.generate.call_count, 1)

    def test_clear_stage_question_uses_separate_verbatim_source_scopes(self):
        from copy import deepcopy
        question='what are the three main semiconductor manufacturing stages?'
        context=report();operations=context['results'][0]['context_parts'][0]
        operations['text']='# Product Flow\n\nManufacturing involves three key stages: fabrication, assembly, and testing.'
        readiness=deepcopy(operations);readiness.update(chunk_id='c2',text='# Semiconductor Manufacturing Stages\n\nIn chip manufacturing, there are three main stages before a product is ready for the market: Multi-Project Wafer, Engineering Sample, and Mass Production.')
        context['results'][0]['context_parts'].append(readiness)
        fallback=provider('ollama')
        result=generate_answer(question,context,lambda _:True,
            primary=provider('cohere',{'status':'clarification_needed','claims':[]}),fallback=fallback)
        self.assertEqual(result['status'],'answered')
        self.assertEqual(result['answer_protocol'],'verbatim_stage_extracts_v1')
        self.assertEqual(result['provider'],'source_extracts')
        self.assertEqual(len(result['claims']),2)
        self.assertIn('not one combined sequence',result['text'])
        self.assertIn('fabrication, assembly, and testing',result['text'])
        self.assertIn('Multi-Project Wafer, Engineering Sample, and Mass Production',result['text'])
        self.assertEqual({c['chunk_id'] for c in result['citations']},{'c1','c2'})
        for claim in result['claims']:self.assertIn(claim['text'],claim['supports'][0]['quote'])
        fallback.generate.assert_not_called()
        # The recovery copies the list actually supplied, not remembered names.
        context['results'][0]['context_parts']=[operations]
        operations['text']='Manufacturing includes three main stages: alpha preparation, beta handling, and gamma inspection.'
        result=generate_answer(question,context,lambda _:True,primary=provider('cohere',{'status':'clarification_needed','claims':[]}))
        self.assertEqual(result['status'],'answered');self.assertIn('alpha preparation',result['text'])
        self.assertNotIn('fabrication',result['text'])

    def test_stage_recovery_does_not_answer_extra_constraints_or_uncertain_evidence(self):
        from copy import deepcopy
        question='What are the three main semiconductor manufacturing stages?'
        context=report();part=context['results'][0]['context_parts'][0]
        part['text']='Manufacturing includes three main stages: preparation, processing, and inspection.'
        for q in [question[:-1]+' and their exact costs?',question[:-1]+' at TSMC?',question.replace('three','four'),question.replace('are','are not')]:
            result=generate_answer(q,context,lambda _:True,primary=provider('cohere',{'status':'clarification_needed','claims':[]}))
            self.assertEqual(result['status'],'clarification_needed');self.assertEqual(result['claims'],[])
        for extra in [{'review_required':True},{'evidence_status':'pending'},{'chunk_type':'table_row'},
                      {'text':'Image text (OCR): '+part['text']},
                      {'text':'Manufacturing includes three main stages: preparation and inspection.'},
                      {'text':'Manufacturing does not include three main stages: preparation, processing, and inspection.'}]:
            suspect=deepcopy(context);suspect['results'][0]['context_parts'][0].update(extra)
            result=generate_answer(question,suspect,lambda _:True,primary=provider('cohere',{'status':'clarification_needed','claims':[]}))
            self.assertEqual(result['status'],'clarification_needed');self.assertEqual(result['claims'],[])
        conflict=deepcopy(part);conflict.update(chunk_id='c2',text='Manufacturing includes three main stages: different preparation, other processing, and inspection.')
        context['results'][0]['context_parts'].append(conflict)
        result=generate_answer(question,context,lambda _:True,primary=provider('cohere',{'status':'clarification_needed','claims':[]}))
        self.assertEqual(result['status'],'clarification_needed')

    def test_direct_stage_evidence_recovers_false_abstention_and_preserves_revocation(self):
        context=report();context['results'][0]['context_parts'][0]['text']='Manufacturing involves three key stages: preparation, processing, and inspection.'
        question='What are the three main semiconductor manufacturing stages?'
        primary=provider('cohere',{'status':'insufficient_evidence','claims':[]});fallback=provider('ollama')
        result=generate_answer(question,context,lambda _:True,primary=primary,fallback=fallback)
        self.assertEqual(result['status'],'answered');fallback.generate.assert_not_called()
        active=True
        primary=provider('cohere')
        def revoked(*args):
            nonlocal active
            active=False
            return json.dumps({'status':'clarification_needed','claims':[]})
        primary.generate.side_effect=revoked
        result=generate_answer(question,context,lambda _:active,primary=primary,fallback=fallback)
        self.assertEqual(result['status'],'evidence_changed');self.assertEqual(result['claims'],[])

    def test_parametric_outputs_cannot_be_attributed_from_generic_wafer_sorting(self):
        from gsme_rag.generation.answers import Claim, Support, validate_claim
        sorting = "# Wafer Level Test\n\nMain Outputs: Wafer Map, Test Log, Yield Report, and Bin Summary"
        parametric = "WAT Report: Lists measured values per parameter with Spec High / Spec Low."
        sources = {'E1': {'text': sorting}, 'E2': {'text': parametric}}
        mixed = Claim(text='Parametric testing generates wafer maps and bin summaries.',
                      supports=[Support(source_id='E1', quote=sorting)])
        question = 'What are the main outputs of parametric wafer testing?'
        with self.assertRaisesRegex(InvalidAnswer, 'parametric-specific'):
            validate_claim(mixed, sources, question)
        specific = Claim(text='Parametric testing produces WAT reports.',
                         supports=[Support(source_id='E2', quote=parametric)])
        validate_claim(specific, sources, question)
        # Do not ban a sorting answer when that is the actual requested scope.
        validate_claim(mixed, sources, 'What are the outputs of wafer die sorting?')

    def test_clear_comparison_with_both_definitions_uses_source_sentences_not_vague_clarification(self):
        from copy import deepcopy
        source=report();fabless=source['results'][0]['context_parts'][0]
        fabless['text']='# Fabless vs IDM\n\nFabless semiconductor companies design chips without their own manufacturing facilities. They rely on third-party foundries.'
        idm=deepcopy(fabless);idm.update(chunk_id='c2',text='# Fabless vs IDM\n\nIn contrast, IDMs own and operate their fabrication facilities. They perform design and manufacturing.')
        source['results'][0]['context_parts'].append(idm)
        primary=provider('cohere',{'status':'clarification_needed','claims':[]})
        result=generate_answer('What is the difference between fabless companies and IDMs?',source,lambda _:True,primary=primary)
        self.assertEqual(result['status'],'answered')
        self.assertEqual(result['answer_protocol'],'verbatim_comparison_extracts_v1')
        self.assertEqual(result['provider'],'source_extracts')
        self.assertIn('IDMs own and operate',result['text'])
        self.assertEqual({c['chunk_id'] for c in result['citations']},{'c1','c2'})
        refusal = provider('cohere',{'status':'insufficient_evidence','claims':[]})
        recovered = generate_answer('What is the difference between fabless companies and IDMs?',
                                   source,lambda _:True,primary=refusal)
        self.assertEqual(recovered['status'],'answered')
        self.assertEqual(recovered['answer_protocol'],'verbatim_comparison_extracts_v1')
        unsupported = generate_answer('Compare fabless and IDM costs in 2030',source,
                                      lambda _:True,primary=refusal)
        self.assertEqual(unsupported['status'],'insufficient_evidence')
        constrained=generate_answer('Compare fabless and IDM costs in 2030',source,lambda _:True,primary=primary)
        self.assertEqual(constrained['status'],'clarification_needed')

    def test_fabless_idm_intro_is_not_a_definition_and_idp_requires_clarification(self):
        intro = '# Chapter 1\n## 1.4 Fabless vs IDM\n\nIn the semiconductor industry, the terms "Fabless" and "Integrated Device Manufacturer (IDM)" represent two distinct business models.'
        context = report(); context['results'][0]['context_parts'][0]['text'] = intro
        primary = provider('cohere')
        for question, status, reason in [
            ('What is the difference between fabless companies and IDMs?', 'insufficient_evidence','comparison_definition_missing'),
            ('Fabless vs IDP', 'clarification_needed','ambiguous_semiconductor_acronym')]:
            result = generate_answer(question, context, lambda _:True, primary=primary)
            self.assertEqual(result['status'], status)
            self.assertEqual(result['reason'], reason)
        primary.generate.assert_not_called()

    def test_idm_claim_must_cite_definition_not_intro_even_if_definition_is_in_context(self):
        from copy import deepcopy
        context = report()
        part = context['results'][0]['context_parts'][0]
        part['text'] = 'Fabless and Integrated Device Manufacturer (IDM) represent distinct business models.'
        definition = deepcopy(part); definition.update(chunk_id='c2',text='IDMs own and operate their own semiconductor fabrication facilities.')
        context['results'][0]['context_parts'].append(definition)
        fabricated = {'status':'answered','claims':[{'text':'IDMs own their fabrication facilities.',
                       'supports':[{'quote_id':'E1Q1'}]}]}
        failed = generate_answer('Fabless vs IDM', context, lambda _:True, primary=provider('cohere',fabricated))
        self.assertEqual(failed['status'],'answer_validation_failed')
        fabricated['claims'][0]['supports']=[{'quote_id':'E2Q1'}]
        good = generate_answer('Fabless vs IDM', context, lambda _:True, primary=provider('cohere',fabricated))
        self.assertEqual(good['status'],'answered')

    def test_repeat_question_and_reordered_same_evidence_reuse_validated_answer(self):
        from copy import deepcopy
        cache=AnswerCache()
        source=report()
        extra=deepcopy(source["results"][0])
        extra["context_parts"][0]["chunk_id"]="c2"
        source["results"].append(extra)
        primary=provider("cohere")
        first=generate_answer("Who?",source,lambda _:True,primary=primary,cache=cache,cache_scope="owner")
        first["claims"][0]["text"]="Caller mutation must not change cached text"
        source["results"].reverse()
        second=generate_answer("Who?",source,lambda _:True,primary=primary,cache=cache,cache_scope="owner")
        self.assertTrue(second["cache_hit"])
        self.assertEqual(second["claims"][0]["text"],"Contact Example Team.")
        self.assertEqual(first["context_fingerprint"],second["context_fingerprint"])
        self.assertEqual(primary.generate.call_count,1)

    def test_cache_never_releases_revoked_evidence(self):
        cache=AnswerCache();primary=provider("cohere")
        generate_answer("Who?",report(),lambda _:True,primary=primary,cache=cache)
        result=generate_answer("Who?",report(),lambda _:False,primary=primary,cache=cache)
        self.assertEqual(result["status"],"evidence_changed")
        self.assertEqual(result["claims"],[])
        self.assertFalse(result["cache_hit"])
        self.assertEqual(primary.generate.call_count,1)

    def test_canonical_source_ids_preserve_split_unit_reading_order(self):
        from copy import deepcopy
        source=report()
        first=source["results"][0]["context_parts"][0]
        first.update(chunk_id="z-first",chunk_index=1,part_index=0)
        second=deepcopy(first);second.update(chunk_id="a-second",chunk_index=2,part_index=1)
        source["results"][0]["context_parts"]=[second,first]
        primary=provider("cohere")
        generate_answer("Who?",source,lambda _:True,primary=primary)
        self.assertEqual(primary.generate.call_args.args[1][0]["source_id"],"E1")
        result=generate_answer("Who?",source,lambda _:True,primary=primary)
        self.assertEqual(result["citations"][0]["chunk_id"],"z-first")

    def test_cache_isolates_question_owner_model_and_review_snapshot(self):
        from copy import deepcopy
        cache=AnswerCache();primary=provider("cohere")
        def run(question="Who?",scope="alice",source=None):
            return generate_answer(question,source or report(),lambda _:True,primary=primary,cache=cache,cache_scope=scope)
        run()
        self.assertTrue(run()["cache_hit"])
        self.assertFalse(run(question="Who is not the contact?")["cache_hit"])
        self.assertFalse(run(scope="bob")["cache_hit"])
        primary.model="changed-model"
        self.assertFalse(run()["cache_hit"])
        for field,value in [("approval_order",2),("version_id","v2"),("source_sha256","b"*64),
                            ("text",report()["results"][0]["context_parts"][0]["text"]+" Extra source context.")]:
            changed=deepcopy(report());changed["results"][0]["context_parts"][0][field]=value
            self.assertFalse(run(source=changed)["cache_hit"])

    def test_cache_rechecks_access_after_lookup_and_does_not_cache_fallback(self):
        cache=AnswerCache();primary=provider("cohere")
        generate_answer("Who?",report(),lambda _:True,primary=primary,cache=cache)
        checks=Mock(side_effect=[True,False])
        revoked=generate_answer("Who?",report(),checks,primary=primary,cache=cache)
        self.assertEqual(revoked["status"],"evidence_changed")
        self.assertEqual(revoked["claims"],[])
        outage=provider("cohere",error=AnswerProviderUnavailable())
        for _ in range(2):
            result=generate_answer("Other question?",report(),lambda _:True,primary=outage,
                                   fallback=provider("ollama"),cache=cache)
            self.assertTrue(result["fallback_used"])
            self.assertFalse(result["cache_hit"])
        self.assertEqual(outage.generate.call_count,2)

    def test_cache_has_expiry_and_bounded_memory_and_does_not_cache_invalid_answers(self):
        now=Mock(return_value=0)
        cache=AnswerCache(ttl=2,max_entries=1,max_bytes=100,clock=now)
        cache.put("a",{"text":"one"});cache.put("b",{"text":"two"})
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("b"),{"text":"two"})
        cache.put("huge",{"text":"x"*101})
        self.assertIsNone(cache.get("huge"))
        self.assertLessEqual(cache.size,100)
        now.return_value=3
        self.assertIsNone(cache.get("b"))
        primary=provider("cohere",{"status":"answered","claims":[]})
        invalid_cache=AnswerCache()
        for _ in range(2):
            result=generate_answer("Who?",report(),lambda _:True,primary=primary,cache=invalid_cache)
            self.assertEqual(result["status"],"answer_validation_failed")
        self.assertEqual(primary.generate.call_count,2)

    def test_broad_topic_overview_and_flowchart_sequence_rules_are_explicit(self):
        from gsme_rag.generation.answers import messages_for
        messages = messages_for("about TSMC", [])
        self.assertIn('breadth alone is not ambiguity', messages[0]["content"])
        self.assertIn('Text order of flowchart labels does not verify arrows', messages[0]["content"])
        self.assertEqual(json.loads(messages[1]["content"])["question"], "about TSMC")

    def test_answer_timing_includes_provider_latency(self):
        clock = Mock()
        clock.perf_counter.side_effect = [10, 12.5]
        with patch("gsme_rag.generation.answers.time", clock):
            result = generate_answer("Who?", report(), lambda _: True, primary=provider("cohere"))
        self.assertEqual(result["timings_ms"]["total"], 2500)
    def test_passage_selection_copies_source_exactly_without_model_quoting(self):
        draft = {"status": "answered", "claims": [{"text": "Contact Example Team.", "supports": [{"quote_id": "E1Q1"}]}]}
        result = generate_answer("Who?", report(), lambda _: True, primary=provider("cohere", draft))
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["claims"][0]["supports"][0]["quote"], report()["results"][0]["context_parts"][0]["text"])
        draft["claims"][0]["supports"][0]["quote_id"] = "UNKNOWN"
        result = generate_answer("Who?", report(), lambda _: True, primary=provider("cohere", draft))
        self.assertEqual(result["status"], "answer_validation_failed")

    def test_selected_intact_reviewed_table_is_not_truncated_to_quote_limit(self):
        source = report()
        text = "Source-verified synthetic table field. " * 60
        source["results"][0]["context_parts"][0].update(text=text, chunk_type="table_row", review_required=True)
        draft = {"status": "answered", "claims": [{"text": "Synthetic table field.", "supports": [{"quote_id": "E1Q1"}]}]}
        result = generate_answer("Which field?", source, lambda _: True, primary=provider("cohere", draft))
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["claims"][0]["supports"][0]["quote"], text)
    def test_primary_citations_keep_hash_page_and_do_not_call_fallback(self):
        primary, fallback = provider("cohere"), provider("ollama")
        result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
        self.assertEqual(result["status"], "answered")
        self.assertIn("[E1]", result["text"])
        self.assertEqual(result["citations"][0]["source_sha256"], "a" * 64)
        self.assertFalse(result["fallback_used"])
        fallback.generate.assert_not_called()

    def test_operational_outage_uses_local_provider_with_identical_evidence(self):
        primary, fallback = provider("cohere", error=AnswerProviderUnavailable()), provider("ollama")
        result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["provider"], "ollama")
        self.assertEqual(primary.generate.call_args, fallback.generate.call_args)

    def test_insufficient_evidence_and_clarification_do_not_try_second_model(self):
        for status in ["insufficient_evidence", "clarification_needed"]:
            primary, fallback = provider("cohere", {"status": status, "claims": []}), provider("ollama")
            result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
            self.assertEqual(result["status"], status)
            self.assertEqual(result["answer_protocol"], "passage_selection_v1")
            fallback.generate.assert_not_called()

    def test_both_services_unavailable_returns_message_not_generated_claims(self):
        primary = provider("cohere", error=AnswerProviderUnavailable())
        fallback = provider("ollama", error=AnswerProviderUnavailable())
        result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
        self.assertEqual(result["status"], "provider_unavailable")
        self.assertEqual(result["claims"], [])

    def test_unknown_sources_changed_quotes_and_inconsistent_status_fail_closed(self):
        bad = answer()
        bad["claims"][0]["supports"][0]["source_id"] = "E999"
        modified = answer()
        modified["claims"][0]["supports"][0]["quote"] = "Invented value 912 percent"
        for value in [bad, modified, {"status": "answered", "claims": []},
                      {"status": "insufficient_evidence", "claims": answer()["claims"]}]:
            primary, fallback = provider("cohere", value), provider("ollama")
            result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
            self.assertEqual(result["status"], "answer_validation_failed")
            self.assertEqual(result["claims"], [])
            fallback.generate.assert_not_called()

    def test_unparseable_or_truncated_answer_does_not_trigger_model_hopping(self):
        primary, fallback = provider("cohere"), provider("ollama")
        for invalid in ["not JSON", '{"status":',
                        'Unrequested analysis must not be exposed. {"status":"insufficient_evidence","claims":[]}']:
            primary.generate.return_value = invalid
            result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
            self.assertEqual(result["status"], "answer_validation_failed")
        primary.generate.side_effect = InvalidAnswer()
        result = generate_answer("Who?", report(), lambda _: True, primary=primary, fallback=fallback)
        self.assertEqual(result["status"], "answer_validation_failed")
        fallback.generate.assert_not_called()

    def test_revocation_before_send_after_send_and_before_fallback(self):
        for states in [[False], [True, False]]:
            primary, fallback = provider("cohere"), provider("ollama")
            if len(states) == 2:
                primary.generate.side_effect = AnswerProviderUnavailable()
            current = Mock(side_effect=states)
            result = generate_answer("Who?", report(), current, primary=primary, fallback=fallback)
            self.assertEqual(result["status"], "evidence_changed")
            fallback.generate.assert_not_called()
        primary = provider("cohere")
        result = generate_answer("Who?", report(), Mock(side_effect=[True, False]), primary=primary)
        self.assertEqual(result["status"], "evidence_changed")
        self.assertEqual(result["citations"], [])

    def test_empty_synthetic_unreranked_and_incomplete_context_make_no_calls(self):
        for changes in [{"results": []}, {"synthetic": True}, {"reranking_status": "failed"},
                        {"results": [{"context_complete": False}]}]:
            primary = provider("cohere")
            result = generate_answer("Who?", {**report(), **changes}, lambda _: True, primary=primary)
            self.assertEqual(result["status"], "insufficient_evidence")
            primary.generate.assert_not_called()

    def test_oversized_prompt_is_not_silently_truncated(self):
        primary = provider("cohere")
        result = generate_answer("q" * 10000, report(), lambda _: True, primary=primary)
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertIn("answer_budget_omitted_whole_passage", result["warnings"])
        primary.generate.assert_not_called()

    def test_invented_numbers_or_links_fail_even_with_a_valid_quote(self):
        for text in ["The deadline is 42 days.", "Use https://invented.example/schedule"]:
            draft = answer()
            draft["claims"][0]["text"] = text
            result = generate_answer("Who?", report(), lambda _: True, primary=provider("cohere", draft))
            self.assertEqual(result["status"], "answer_validation_failed")

    def test_separate_permission_and_api_boundary_reject_before_retrieval(self):
        with patch.dict(os.environ, {"COHERE_API_KEY": "synthetic", "GSME_EXTERNAL_CONTENT_APPROVED": "yes",
                                    "GSME_ANSWER_CONTENT_APPROVED": "no"}):
            with self.assertRaisesRegex(ValueError, "GSME_ANSWER_CONTENT_APPROVED"):
                require_answer_permission(True)
            with patch.dict(os.environ, {"GSME_REVIEW_AUTH_TOKEN": "synthetic-long-access-token"}):
                store = Mock()
                app = create_admin_app(Settings("postgresql://unused", "http://127.0.0.1:6333", Path("data")), store)
                with TestClient(app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 12345)) as client:
                    body = {"tenant": "test", "question": "Who?", "generate_answer": True, "confirm_answer_external": True}
                    response = client.post("/api/retrieve", json=body, headers={"X-GSME-Token": "synthetic-long-access-token"})
                    self.assertEqual(response.status_code, 400)
                    store.retrieval_scope.assert_not_called()

    def test_local_client_fixed_endpoint_no_proxy_tools_redirects_or_model_pull(self):
        response = Mock()
        response.json.return_value = {"done": True, "done_reason": "stop", "message": {"content": json.dumps(answer())}}
        with patch("gsme_rag.generation.answers.httpx.Client") as factory:
            client = factory.return_value.__enter__.return_value
            client.post.return_value = response
            result = OllamaAnswers(AnswerSettings()).generate("Who?", [])
            self.assertEqual(json.loads(result)["status"], "answered")
            self.assertFalse(factory.call_args.kwargs["trust_env"])
            self.assertFalse(factory.call_args.kwargs["follow_redirects"])
            self.assertEqual(client.post.call_args.args, ("http://127.0.0.1:11434/api/chat",))
            self.assertEqual(client.post.call_args.kwargs["json"]["model"], "qwen3:4b")
            self.assertFalse(client.post.call_args.kwargs["json"]["think"])

    def test_opt_in_api_attaches_answer_and_uses_tenant_scoped_source_recheck(self):
        token = "synthetic-long-access-token"
        with patch.dict(os.environ, {"GSME_REVIEW_AUTH_TOKEN": token, "COHERE_API_KEY": "synthetic",
            "GSME_EXTERNAL_CONTENT_APPROVED": "yes", "GSME_ANSWER_CONTENT_APPROVED": "yes"}):
            store, vectors = Mock(), Mock()
            settings = Settings("postgresql://unused", "http://127.0.0.1:6333", Path("data"))
            result = report()
            with patch("gsme_rag.storage.admin._provider"), patch("gsme_rag.storage.admin.CohereReranker"), \
                 patch("gsme_rag.storage.admin.QdrantEvidence", return_value=vectors), \
                 patch("gsme_rag.storage.admin.retrieve", return_value=result), \
                 patch("gsme_rag.storage.admin.generate_answer", return_value={"status": "insufficient_evidence"}) as generate:
                with TestClient(create_admin_app(settings, store), base_url="http://127.0.0.1:8010",
                                client=("127.0.0.1", 12345)) as client:
                    body = {"tenant": "workspace-a", "question": "Who?", "confirm_external": True,
                            "generate_answer": True, "confirm_answer_external": True}
                    response = client.post("/api/retrieve", json=body, headers={"X-GSME-Token": token})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["answer"]["status"], "insufficient_evidence")
                    callback = generate.call_args.args[2]
                    callback({"version_id": "v", "chunk_id": "c"})
                    store.is_source_current_approved.assert_called_with("workspace-a", "v", "c")
                    vectors.client.close.assert_called_once()

    def test_command_sdk_shape_and_failure_classification(self):
        from types import SimpleNamespace
        client = Mock()
        client.chat.return_value = SimpleNamespace(finish_reason="COMPLETE", message=SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(answer()))]))
        with patch.dict(os.environ, {"COHERE_API_KEY": "synthetic"}), patch("cohere.ClientV2", return_value=client):
            self.assertEqual(json.loads(CommandAnswers(AnswerSettings()).generate("Who?", []))["status"], "answered")
            wire_format = client.chat.call_args.kwargs["response_format"]
            self.assertIn("schema", wire_format)
            encoded = json.dumps(wire_format["schema"])
            for keyword in ["minLength", "maxLength", "minItems", "maxItems", "$ref"]:
                self.assertNotIn(keyword, encoded)
            self.assertNotIn("documents", client.chat.call_args.kwargs)
            self.assertEqual(client.chat.call_args.kwargs["thinking"], {"type": "enabled", "token_budget": 256})
            self.assertEqual(client.chat.call_args.kwargs["max_tokens"], 1280)
            self.assertEqual(client.chat.call_args.kwargs["request_options"]["max_retries"], 0)
            CommandAnswers(AnswerSettings(command_model="command-a-03-2025")).generate("Who?", [])
            self.assertNotIn("thinking", client.chat.call_args.kwargs)
            self.assertEqual(client.chat.call_args.kwargs["max_tokens"], 1024)
            client.chat.return_value.finish_reason = "MAX_TOKENS"
            with self.assertRaisesRegex(InvalidAnswer, "incomplete"):
                CommandAnswers(AnswerSettings()).generate("Who?", [])
            client.chat.return_value.finish_reason = "COMPLETE"
            for error in [httpx.ConnectError("private payload must not escape"),
                          type("Error", (Exception,), {"status_code": 429})("private key")]:
                client.chat.side_effect = error
                with self.assertRaisesRegex(AnswerProviderUnavailable, "^Primary answer provider unavailable$"):
                    CommandAnswers(AnswerSettings()).generate("Who?", [])
            client.chat.side_effect = ValueError("private request")
            with self.assertRaises(InvalidAnswer):
                CommandAnswers(AnswerSettings()).generate("Who?", [])
