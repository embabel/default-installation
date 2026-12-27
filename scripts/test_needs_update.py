"""Which realms `build-realms-index.py` marks `needsUpdate`. No token and no network:

    python3 -m unittest discover -s scripts
"""

import contextlib
import importlib.util
import io
import json
import time
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("build_realms_index", Path(__file__).with_name("build-realms-index.py"))
index = importlib.util.module_from_spec(spec)
spec.loader.exec_module(index)

REPO = "embabel-worlds/realm-demo"
BUILT = json.dumps({"entries": [{"name": "look"}]})


def realm_ts(fields: str) -> str:
    return 'import type { Realm } from "@embabel/realm-types";\n\nexport default {\n  name: "demo",\n' + fields + "\n} satisfies Realm;\n"


class NeedsUpdateTest(unittest.TestCase):
    def setUp(self):
        self.said = io.StringIO()
        self.asked = []
        index.UNREAD.clear()

    def judge(self, files: dict, declared: dict | None = None) -> bool:
        def get(url, accept=None):
            self.asked.append(url)
            if "/git/trees/" in url:
                return json.dumps({"tree": [{"path": p} for p in files]}).encode()
            return files[url.split("/contents/")[1]].encode()

        with mock.patch.object(index, "get", get), contextlib.redirect_stderr(self.said):
            return index.needs_update(REPO, declared or {})

    # realm.yml

    def test_docker_in_realm_yml(self):
        self.assertTrue(self.judge({"dist/manifest.json": BUILT, "dist/api/look.js": ""}, {"host": "docker"}))
        self.assertTrue(self.judge({"dist/manifest.json": BUILT}, {"host": " Docker "}))
        self.assertTrue(self.judge({"wasm/handlers.py": ""}, {"host": "docker"}))

    def test_docker_in_realm_yml_with_no_functions(self):
        self.assertFalse(self.judge({"realm.yml": ""}, {"host": "docker"}))
        self.assertFalse(self.judge({"dist/manifest.json": '{"entries": []}'}, {"host": "docker"}))

    def test_a_node_bundle_that_names_no_host(self):
        self.assertTrue(self.judge({"dist/manifest.json": BUILT}))
        self.assertFalse(self.judge({"dist/manifest.json": BUILT, "wasm/handlers.ts": ""}))
        self.assertFalse(self.judge({"dist/manifest.json": BUILT, "dist/handlers.wasm": ""}))

    def test_wasm_or_an_unknown_host_in_realm_yml(self):
        for host in ("wasm", "elsewhere"):
            self.assertFalse(self.judge({"dist/manifest.json": BUILT}, {"host": host}))

    def test_no_functions_at_all(self):
        self.assertFalse(self.judge({"realm.yml": "", "types/a.yml": ""}))
        self.assertEqual(len(self.asked), 1)

    # realm.ts

    def ts(self, source: str, declared: dict | None = None) -> bool:
        return self.judge({"realm.ts": source, "wasm/handlers.py": ""}, declared)

    def test_docker_in_realm_ts(self):
        handlers = "  handlers: { look: { description: \"It's {here}\" } },"
        for fields in (
            '  host: "docker",\n' + handlers,
            handlers + "\n  'host': 'docker' as const",
            '  host: "docker",\n  handlers,',
            '  host: "docker", // for now\n  typeMethods: [{ on: "Demo" }],',
            '  // Set host: "wasm" once it moves.\n  note: `${1} {`,\n  host: "docker",\n' + handlers,
            '  runtime: "python",\n  host: "docker",\n' + handlers,
        ):
            with self.subTest(fields):
                self.assertTrue(self.ts(realm_ts(fields)))
        self.assertEqual(self.said.getvalue(), "")

    def test_the_ways_a_realm_ts_exports_its_object(self):
        body = '{\n  name: "demo",\n  host: "docker",\n  handlers,\n  types: {\n    realm: { host: "wasm" },\n  },\n}'
        for source in (
            f"export default defineRealm({body});",
            f"export default {body}",
            f"export default {body} as Realm;\nfunction later() {{}}",
            f"export default {body};\n".replace("\n", "\r\n"),
        ):
            with self.subTest(source):
                self.assertTrue(self.ts(source))

    def test_wasm_by_default_in_realm_ts(self):
        handlers = "\n  handlers: { look: {} },"
        for fields in (
            '  host: "wasm",\n  description: "Built for Wasm, and for the host \\"docker\\" too",',
            '  // host: "docker",\n  host: "wasm",',
            '  host: "wasm",\n  types: {\n    Box: { host: "docker" },\n  },',
            '  tags: ["docker"],',
        ):
            with self.subTest(fields):
                self.assertFalse(self.ts(realm_ts(fields + handlers)))
        self.assertEqual(self.said.getvalue(), "")

    def test_docker_in_realm_ts_with_no_functions(self):
        for fields in (
            '  host: "docker",',
            '  host: "docker",\n  handlers: {},\n  typeMethods: [],',
            '  host: "docker",\n  handlers: {}, // none yet',
            '  host: "docker",\n  handlers: {\n  },',
            '  host: "docker",\n  handlers: {\n    // look: { description: "Look" },\n  },\n  typeMethods: [\n    // none yet\n  ],',
        ):
            with self.subTest(fields):
                self.assertFalse(self.ts(realm_ts(fields)))

    def test_realm_ts_decides_over_realm_yml(self):
        handlers = "\n  handlers: { look: {} },"
        self.assertFalse(self.ts(realm_ts('  host: "wasm",' + handlers), {"host": "docker"}))
        self.assertTrue(self.ts(realm_ts('  host: "docker",' + handlers), {"host": "wasm"}))

    def test_a_realm_ts_that_does_not_settle_it_is_not_marked_and_is_named(self):
        handlers = "\n  handlers: { look: {} },"
        docker = '  host: "docker",' + handlers
        for source in (
            realm_ts('  host: HOST === "docker" ? "docker" : "wasm",' + handlers),
            realm_ts("  host: HOST," + handlers),
            realm_ts("  host," + handlers),
            realm_ts("  host: `docker`," + handlers),
            realm_ts(docker + "\n  ...rest,"),
            realm_ts(docker + '\n  ...{\n    host: "wasm",\n  },'),
            realm_ts(docker + "\n  ... rest,"),
            realm_ts(docker + '\n  ["ho" + "st"]: "wasm",'),
            realm_ts(docker + '\n  version: "1", host: "wasm",'),
            realm_ts('  get host() { return "docker" },' + handlers),
            realm_ts("  /*\n" + docker + "\n  */" + handlers),
            realm_ts("  description: `\n" + docker + "\n  `," + handlers),
            realm_ts('  host: "docker",\n  /*' + handlers + "\n  */"),
            realm_ts("  handlers,\n  /*\n  host: \"docker\",\n  */"),
            realm_ts('  host: "docker",\n  description: `' + handlers + "\n  `,"),
            'export default {\n    host: "docker",\n    handlers,\n};',
            'export default {\n\thost: "docker",\n\thandlers,\n};',
            realm_ts('  types: { Box: { host: "docker" } },' + handlers),
            "/*\n" + realm_ts(docker) + "*/\nexport default other;",
            "export default build({\n" + docker + "\n});",
            "export default {\n" + docker + "\n}.other;",
            "export default defineRealm({\n" + docker + '\n}).with({ host: "wasm" });',
            "const realm = {\n" + docker + '\n};\nrealm.host = "wasm";\nexport default realm;',
            'export { realm as default } from "./realm/index.ts";',
            "export default {\n" + docker,
            "export default",
            "",
        ):
            with self.subTest(source):
                self.said.seek(0)
                self.said.truncate()
                self.assertFalse(self.ts(source))
                self.assertIn(f"{REPO}/realm.ts", self.said.getvalue())

    def test_odd_text_is_read_in_little_time(self):
        for text in (")/*", "export default {\n", "export default {", "`", "  ...", "  host ", "  host: ", "\n", " "):
            with self.subTest(text):
                started = time.monotonic()
                self.assertFalse(self.ts(realm_ts("  handlers,\n" + text * (200_000 // len(text)))))
                self.assertLess(time.monotonic() - started, 5)

    def test_a_realm_ts_costs_one_request_more_than_its_file_list(self):
        self.ts(realm_ts('  host: "docker",\n  handlers,'))
        self.assertEqual(len(self.asked), 2)

    def test_a_realm_ts_that_could_not_be_read_keeps_its_published_mark(self):
        repo = {"name": "realm-demo", "full_name": REPO, "clone_url": "c", "html_url": "h"}

        def get(url, accept=None):
            if "/git/trees/" in url:
                return b'{"tree": [{"path": "realm.ts"}]}'
            if url.endswith("/realm.ts"):
                index.UNREAD.add(url)
            return None

        with mock.patch.object(index, "get", get):
            self.assertTrue(index.entry(repo, [], {"demo"})["needsUpdate"])
            self.assertNotIn("needsUpdate", index.entry(repo, [], set()))


if __name__ == "__main__":
    unittest.main()
