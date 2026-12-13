"""Workflow defects that recurred in review, checked so they cannot return.

Runs on Linux with the standard library only, inside the fast check.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github' / 'workflows'


def requirement_pins(text):
    pins = {}
    for line in text.splitlines():
        name, sep, version = line.strip().partition('==')
        if sep:
            pins[normalize(name)] = version.strip()
    return pins


def normalize(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def code_lines(text):
    """Workflow lines with YAML comment lines dropped and shell continuations joined."""
    lines, pending = [], ''
    for line in text.splitlines():
        if line.strip().startswith('#'):
            continue
        if line.rstrip().endswith('\\'):
            pending += line.rstrip()[:-1] + ' '
            continue
        lines.append(pending + line)
        pending = ''
    return lines


def pip_install_problems(text, pins):
    # Defect: #10 installed `av` unpinned in the required performance check, and three
    # workflows installed cryptography/psutil/pywin32 unpinned, so a new release could
    # change a check on a pull request that touched nothing.
    problems = []
    for line in code_lines(text):
        _, found, args = line.partition('pip install')
        if not found:
            continue
        words = args.replace('"', ' ').replace("'", ' ').split()
        skip_next = False
        for word in words:
            if skip_next:
                skip_next = False
            elif word in ('-r', '--requirement'):
                skip_next = True
            elif word.startswith('-') or word in ('|', '&&', ';'):
                continue
            elif '==' not in word:
                problems.append(f'{word}: pin it with ==, using the version in requirements.txt when it is listed there')
            else:
                name, _, version = word.partition('==')
                wanted = pins.get(normalize(name))
                if wanted and wanted != version:
                    problems.append(f'{word}: requirements.txt pins {name}=={wanted}; use that version')
    return problems


def pull_request_base_problems(text):
    # Defect: #8 and #10 measured against pull_request.base.sha, which does not follow the
    # base branch, so the comparison used the wrong base whenever main had moved.
    return [
        f'{line.strip()}: compare with HEAD^1, the base-branch tip the merge commit was built on'
        for line in code_lines(text) if 'pull_request.base.sha' in line
    ]


class WorkflowRulesTests(unittest.TestCase):
    pins = requirement_pins((ROOT / 'requirements.txt').read_text(encoding='utf-8'))

    def workflow_problems(self, check):
        problems = []
        for path in sorted(WORKFLOWS.glob('*.yml')):
            problems += [f'{path.name}: {problem}' for problem in check(path.read_text(encoding='utf-8'))]
        return problems

    def test_workflows_install_pinned_packages(self):
        self.assertEqual([], self.workflow_problems(lambda text: pip_install_problems(text, self.pins)))

    def test_workflows_do_not_compare_with_pull_request_base_sha(self):
        self.assertEqual([], self.workflow_problems(pull_request_base_problems))

    def test_checks_catch_the_recorded_defects(self):
        pins = {'psutil': '7.2.2'}
        self.assertEqual(2, len(pip_install_problems(
            'run: python -m pip install psutil==7.0.0 \\\n  av\n', pins)))
        self.assertEqual([], pip_install_problems(
            '# pip install anything\nrun: pip install --quiet -r "$T/req.txt" psutil==7.2.2\n', pins))
        self.assertEqual(1, len(pull_request_base_problems(
            'BASE: ${{ github.event.pull_request.base.sha }}\n# pull_request.base.sha is stale\n')))


if __name__ == '__main__':
    unittest.main()
