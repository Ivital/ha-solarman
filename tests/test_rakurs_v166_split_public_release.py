"""Exercise the pinned mixed-baseline release and its actual rollback functions."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "deploy/rakurs/standalone"
HELPER = ROOT / PREFIX / "ops/deploy_v166_web_main.sh"
PIN_PRIVATE = "39e4a518d6b1c5c84dbd680c3e2a0112c6219b45"
PIN_PUBLIC = "a9e6335d951d1f5162ac6326c690c4983d0d1fd0"
FILES = (
    "common_load_profile.py",
    "static/rakurs-equipment-routes.js",
    "static/app-parallel-twin-20261125.js",
    "static/app-stable-20261124.js",
    "static/app.js",
    "static/rakurs-mobile-nav-20261126.js",
    "static/rakurs-product-charts.js",
    "templates/index.html",
)
ALIASES = (
    "app-parallel-twin-20261125.js",
    "app-stable-20261124.js",
    "app.js",
)


class SplitPublicRelease(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "RAKURS CI")
        self.git("config", "user.email", "ci@example.invalid")
        for name in FILES:
            self.put(name, self.content("public", name))
        self.public = self.commit("public baseline")
        for name in FILES:
            if name.startswith("static/"):
                self.put(name, self.content("private", name))
        self.private = self.commit("private baseline")
        for name in FILES:
            if name not in ("static/rakurs-mobile-nav-20261126.js",
                            "static/rakurs-product-charts.js"):
                self.put(name, self.content("release", name))
        self.manifest()
        self.target = self.commit("split baseline release")
        # Substitute fixture commit IDs only in a temporary copy of the real
        # helper; production accepts the literal audited pair above.
        source = HELPER.read_text(encoding="utf-8")
        self.assertIn(PIN_PRIVATE, source)
        self.assertIn(PIN_PUBLIC, source)
        self.source = source.replace(PIN_PRIVATE, self.private).replace(PIN_PUBLIC, self.public)
        self.helper = self.root / "deploy.sh"
        self.helper.write_text(self.source, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], text=True,
            stderr=subprocess.STDOUT,
        ).strip()

    @staticmethod
    def content(version, name):
        # The production aliases are hard links and must retain equal content.
        identity = "app-alias" if name.removeprefix("static/") in ALIASES else name
        return f"{version}: {identity}\n"

    def put(self, name, value):
        path = self.repo / PREFIX / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")

    def manifest(self, public=None, files=FILES):
        self.put("ops/web-release.txt",
                 f"base={self.private}\npublic_base={public or self.public}\n"
                 + "".join(f"{name}\n" for name in files))

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def plan(self, target=None):
        return subprocess.run(
            ["bash", str(self.helper), "--check-plan", target or self.target],
            cwd=self.repo, capture_output=True, text=True,
        )

    def test_exact_pair_and_scope_are_accepted(self):
        result = self.plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"PUBLIC_BASE={self.public}", result.stdout)
        self.assertIn("WEB_RELEASE_PLAN=PASS", result.stdout)
        self.assertEqual([line.removeprefix("WEB_FILE=") for line in result.stdout.splitlines()
                          if line.startswith("WEB_FILE=")], list(FILES))

    def test_unreviewed_base_scope_and_file_mode_are_rejected(self):
        self.manifest(public=self.private)
        bad = self.commit("unreviewed public baseline")
        result = self.plan(bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UNSUPPORTED_PUBLIC_BASELINE", result.stdout)
        self.git("reset", "--hard", self.target)
        self.manifest(files=[name for name in FILES if name != FILES[-2]])
        bad = self.commit("incomplete scope")
        result = self.plan(bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UNSUPPORTED_SPLIT_RELEASE_SCOPE", result.stdout)
        self.git("reset", "--hard", self.target)
        self.git("update-index", "--chmod=+x", PREFIX + "/" + FILES[1])
        self.git("commit", "-qm", "executable asset")
        self.assertNotEqual(self.plan(self.git("rev-parse", "HEAD")).returncode, 0)

    def test_unreviewed_changes_are_rejected(self):
        self.put("static/rakurs-product-charts.js", "unexpected new content\n")
        bad = self.commit("unexpected asset update")
        self.assertNotEqual(self.plan(bad).returncode, 0)
        self.git("reset", "--hard", self.target)
        self.put("unreviewed.py", "unexpected\n")
        bad = self.commit("unreviewed file")
        result = self.plan(bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OUT_OF_SCOPE=", result.stdout)

    def runtime(self, mode):
        # Use the production functions and loops against a real Git fixture,
        # files, hard links and tar backup. Only service/HTTPS calls are stubbed.
        prefix = self.source.split("# Read-only preflight", 1)[0]
        def function(name):
            start = self.source.index(name + "(){")
            end = self.source.index("\n}\n", start) + 2
            return self.source[start:end] + "\n"
        baseline = self.source.split('for dst in "${PATHS[@]}"; do\n    [[ -f "/$dst"', 1)[1]
        baseline = 'for dst in "${PATHS[@]}"; do\n    [[ -f "/$dst"' + baseline.split(
            '# Reject any link to a file outside the exact manifest, rather than break it.', 1)[0]
        install = self.source.split('for dst in "${PATHS[@]}"; do\n    first=${GROUP_FIRST', 1)[1]
        install = 'for dst in "${PATHS[@]}"; do\n    first=${GROUP_FIRST' + install.split(
            'echo ALIASES_PRESERVED=PASS', 1)[0]
        functions = "".join(function(name) for name in
                            ("verify_installed", "verify_http", "replace", "relink", "restore"))
        script = prefix + functions + r'''
REPO=$1
EXPECTED=$2
CASE=$3
MODE=$4
gituser(){ git -C "$REPO" "$@"; }
systemctl(){ :; }
ready(){ :; }
restore_monitor(){ :; }
https(){ cp -- "$PUBLIC/${2##*/}" "$4"; }
load_plan "$EXPECTED"
WORK=$CASE/work
WEB=$CASE/private
PUBLIC=$CASE/public
BACKUP=$CASE/backup
UNIT=test.service
DOMAIN=example.invalid
mkdir -p "$WORK" "$WEB" "$PUBLIC" "$BACKUP"
PATHS=() ASSETS=()
declare -A SOURCE INODE LINK_COUNT GROUP_FIRST
first_alias=
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")" "$WEB/$(dirname "$f")"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    cp "$WORK/base/$f" "$WEB/$f"
    dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    if [[ "$f" == static/* ]]; then
        name=${f#static/}
        prepare_public_asset "$f"
        dst="${PUBLIC#/}/$name"; PATHS+=("$dst"); SOURCE[$dst]=$PUBLIC_SOURCE
        ASSETS+=("$name")
        case "$name" in
            app-parallel-twin-20261125.js|app-stable-20261124.js|app.js)
                if [[ -z "$first_alias" ]]; then
                    cp "$WORK/base/$PUBLIC_SOURCE" "/$dst"
                    first_alias="/$dst"
                else
                    ln "$first_alias" "/$dst"
                fi ;;
            *) cp "$WORK/base/$PUBLIC_SOURCE" "/$dst" ;;
        esac
    fi
done
case "$MODE" in
    wrong_asset) printf 'unexpected\n' > "$PUBLIC/rakurs-equipment-routes.js" ;;
    external_link) ln "$PUBLIC/app.js" "$CASE/outside-manifest.js" ;;
    missing_asset) rm "$PUBLIC/rakurs-product-charts.js" ;;
    symlink_asset)
        rm "$PUBLIC/rakurs-product-charts.js"
        ln -s "$WORK/base/public/static/rakurs-product-charts.js" "$PUBLIC/rakurs-product-charts.js" ;;
    ok) ;;
    *) exit 90 ;;
esac
''' + baseline + r'''
verify_installed base
verify_http base
echo BASELINE_OK
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
''' + install + r'''
verify_http new
echo NEW_OK
printf 'damaged after install\n' > "$PUBLIC/rakurs-equipment-routes.js"
restore
echo RESTORE_OK
'''
        return subprocess.run(
            ["bash", "-c", script, "test", str(self.repo), self.target,
             str(self.root / mode), mode],
            cwd=self.repo, capture_output=True, text=True,
        )

    def test_real_copy_and_rollback_preserve_both_baselines_and_links(self):
        result = self.runtime("ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("BASELINE_OK", result.stdout)
        self.assertIn("NEW_OK", result.stdout)
        self.assertIn("RESTORE_OK", result.stdout)
        private = self.root / "ok" / "private"
        public = self.root / "ok" / "public"
        for name in FILES:
            expected = self.git("show", f"{self.private}:{PREFIX}/{name}") + "\n"
            self.assertEqual((private / name).read_text(), expected)
            if name.startswith("static/"):
                expected = self.git("show", f"{self.public}:{PREFIX}/{name}") + "\n"
                self.assertEqual((public / name.removeprefix("static/")).read_text(), expected)
        self.assertTrue(os.path.samefile(public / ALIASES[0], public / ALIASES[1]))
        self.assertTrue(os.path.samefile(public / ALIASES[0], public / ALIASES[2]))
        self.assertEqual(os.stat(public / ALIASES[0]).st_nlink, 3)

    def test_invalid_baseline_stops_before_install(self):
        for mode in ("wrong_asset", "external_link", "missing_asset", "symlink_asset"):
            with self.subTest(mode=mode):
                result = self.runtime(mode)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("BASELINE_OK", result.stdout)
                self.assertNotIn("NEW_OK", result.stdout)


class CurrentReleasePlan(unittest.TestCase):
    def test_current_manifest_against_real_history_when_available(self):
        manifest = (ROOT / PREFIX / "ops/web-release.txt").read_text(encoding="utf-8")
        if not manifest.startswith(f"base={PIN_PRIVATE}\npublic_base={PIN_PUBLIC}\n"):
            self.skipTest("Another release manifest")
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                              text=True, capture_output=True)
        if head.returncode:
            self.skipTest("No complete repository checkout")
        for revision in (PIN_PRIVATE, PIN_PUBLIC):
            available = subprocess.run(
                ["git", "-C", str(ROOT), "cat-file", "-e", revision],
                capture_output=True,
            )
            if available.returncode:
                self.skipTest("Shallow checkout")
        result = subprocess.run(
            ["bash", str(HELPER), "--check-plan", head.stdout.strip()],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"PUBLIC_BASE={PIN_PUBLIC}", result.stdout)
        self.assertIn("WEB_RELEASE_PLAN=PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
