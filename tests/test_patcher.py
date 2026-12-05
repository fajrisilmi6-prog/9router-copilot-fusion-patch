"""Unit tests for patch_copilot_fusion.py.

Run: python3 -m unittest discover -s tests -v
No third-party packages required.
"""
import importlib.util
import pathlib
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("patcher", REPO / "patch_copilot_fusion.py")
patcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(patcher)


class TestPatcher(unittest.TestCase):
    def _sample(self, td: pathlib.Path) -> pathlib.Path:
        p = td / "5330.js"
        p.write_text(SAMPLE, encoding="utf-8")
        return p

    def test_apply_inserts_fusion_route(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._sample(pathlib.Path(td))
            r = patcher.apply_patch(p, check=False)
            self.assertEqual(r.status, "patched")
            out = p.read_text(encoding="utf-8")
            self.assertIn("executeWithAutoRoute", out)
            self.assertIn("/(luna|astra|sol|claude|gemini|kimi|mai-code)/i.test(b)", out)
            self.assertIn('"minimal"===p.reasoning_effort', out)
            self.assertIn('effort:"low"', out)
            self.assertIn('"minimal"===e.reasoning_effort&&(e.reasoning_effort="low")', out)
            self.assertIn("Copilot-Session-Token", out)
            self.assertIn("copilot-developer-cli", out)
            self.assertIn("api.individual.githubcopilot.com/auto", out)
            self.assertIn("_extraHeaders:extraH", out)
            self.assertIn("executeWithNESProxy", out)
            self.assertIn("executeWithEnginesProxy", out)
            self.assertIn("fetchProxyToken", out)
            self.assertIn("/v1/engines/", out)
            self.assertIn("proxy.individual.githubcopilot.com/chat/completions", out)
            self.assertIn("copilot_internal/v2/token", out)

    def test_second_apply_is_noop(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._sample(pathlib.Path(td))
            patcher.apply_patch(p, check=False)
            before = p.read_text(encoding="utf-8")
            r = patcher.apply_patch(p, check=False)
            self.assertEqual(r.status, "already-patched")
            self.assertEqual(p.read_text(encoding="utf-8"), before)

    def test_unknown_bundle_fails_without_touching_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "5330.js"
            p.write_text("totally different content\n", encoding="utf-8")
            with self.assertRaises(patcher.PatchError):
                patcher.apply_patch(p, check=False)
            self.assertEqual(p.read_text(encoding="utf-8"), "totally different content\n")

    def test_rollback_restores_backup(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._sample(pathlib.Path(td))
            r = patcher.apply_patch(p, check=False)
            self.assertIsNotNone(r.backup)
            self.assertTrue(pathlib.Path(r.backup).exists())
            patcher.restore_backup(p, r.backup)
            self.assertEqual(p.read_text(encoding="utf-8"), SAMPLE)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._sample(pathlib.Path(td))
            r = patcher.apply_patch(p, check=False, dry_run=True)
            self.assertEqual(r.status, "would-patch")
            self.assertEqual(p.read_text(encoding="utf-8"), SAMPLE)

    def test_anchor_report_on_sample(self):
        report = patcher.anchor_report(SAMPLE)
        self.assertEqual(report["marker(executeWithAutoRoute)"], 0)
        for key in ["transformRequest", "claudeRoute", "route",
                    "responsesSig", "responsesHead", "responsesErr"]:
            self.assertEqual(report[key], 1, key)

    def test_find_by_content_ignores_hashed_filename(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "1234.js").write_text("no anchors here\n", encoding="utf-8")
            want = d / "9999-randomhash.js"
            want.write_text(SAMPLE, encoding="utf-8")
            self.assertEqual(patcher._find_chunk_by_content([d]), want)

    def test_check_only_unknown_bundle_reports_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "9999.js"
            p.write_text("totally different content\n", encoding="utf-8")
            self.assertEqual(patcher.main(["--target", str(p), "--check-only"]), 1)


SAMPLE = (
    'async execute(a){let{model:b,log:c}=a;'
    'if(this.isClaudeModel(b))return c?.debug("GITHUB",`Using /v1/messages route for ${b}`),this.executeWithMessagesEndpoint(a);'
    'if(this.knownCodexModels.has(b)&&this.supportsResponsesEndpoint(b))'
    'return c?.debug("GITHUB",`Using cached /responses route for ${b}`),this.executeWithResponsesEndpoint(a);'
    'let d={...a,body:this.sanitizeMessagesForChatCompletions(a.body)},e=await super.execute({...d,proxyOptions:a.proxyOptions||null});'
    'if(e.response.status===g.gx.BAD_REQUEST&&this.supportsResponsesEndpoint(b)){let d=await e.response.clone().text();'
    'if(d.includes("not accessible via the /chat/completions endpoint")||d.includes("The requested model is not supported"))'
    'return c?.warn("GITHUB",`Model ${b} requires /responses. Switching...`),this.knownCodexModels.add(b),this.executeWithResponsesEndpoint(a)}return e}'
    'async executeWithResponsesEndpoint({model:a,body:b,stream:c,credentials:d,signal:e,log:f,proxyOptions:g=null}){'
    'let k=this.config.responsesUrl,n=this.buildHeaders(d,c),p=(0,h.h)(a,b,c,d);'
    'f?.debug("GITHUB","Sending translated request to /responses");'
    'transformRequest(a,b,c,d){let e={...b};return "none"===e.reasoning_effort&&delete e.reasoning_effort,(0,n.c)("github",a,e),e}'
    'let q=await (0,m.proxyAwareFetch)(k,{method:"POST",headers:n,body:JSON.stringify(p),signal:e},g);'
    'if(!q.ok)return{response:q,url:k,headers:n,transformedBody:p};'
)


if __name__ == "__main__":
    unittest.main()
