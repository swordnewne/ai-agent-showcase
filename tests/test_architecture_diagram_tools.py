from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'tools' / 'architecture-diagram-skill' / 'scripts'


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contrast = load_script('contrast_check')
complexity = load_script('complexity_check')


class ContrastToolTest(unittest.TestCase):
    def test_hex_formats_and_validation(self):
        self.assertEqual(contrast.hex_to_rgb('#fff'), (255, 255, 255))
        self.assertEqual(contrast.hex_to_rgb('0d1117'), (13, 17, 23))
        for bad in ('#12345', 'zzzzzz', '', 123):
            with self.assertRaises(ValueError):
                contrast.hex_to_rgb(bad)

    def test_known_ratios(self):
        self.assertAlmostEqual(contrast.contrast_ratio('#000000', '#ffffff'), 21.0, places=5)
        self.assertLess(contrast.contrast_ratio('#f9f', '#ffffff'), 2.0)
        self.assertGreater(contrast.contrast_ratio('#f9f', '#000000'), 11.0)

    def test_cli_exit_codes(self):
        script = str(SCRIPTS / 'contrast_check.py')
        ok = subprocess.run([sys.executable, script, '--bg', '#21262d', '--fg', '#c9d1d9'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(ok.returncode, 0, (ok.stdout or b'').decode('utf-8', 'replace') + (ok.stderr or b'').decode('utf-8', 'replace'))
        low = subprocess.run([sys.executable, script, '--bg', '#f9f', '--fg', '#ffffff'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(low.returncode, 1)
        bad = subprocess.run([sys.executable, script, '--bg', 'badhex1', '--fg', '#fff'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(bad.returncode, 2)


class ComplexityToolTest(unittest.TestCase):
    def test_inline_chain_counts_each_arrow_token(self):
        content = '```mermaid\ngraph LR\n  A --> B --> C\n```\n'
        result = complexity.analyze_mermaid(content)[0]
        self.assertEqual(result['nodes'], 3)
        self.assertEqual(result['edges'], 2)

    def test_crlf_comments_and_edge_labels(self):
        content = '```mermaid\r\ngraph TD\r\n  A[开始] -->|是| B{判断} %% 注释 --> 忽略\r\n  B --> C[结束]\r\n```\r\n'
        result = complexity.analyze_mermaid(content)[0]
        self.assertEqual(result['nodes'], 3)
        self.assertEqual(result['edges'], 2)

    def test_subgraph_directives_not_counted_as_nodes(self):
        content = '''```mermaid
graph TD
  subgraph 执行层
    A[订单] --> B[执行]
  end
  classDef exec fill:#123456,color:#fff
  class A,B exec
```'''
        result = complexity.analyze_mermaid(content)[0]
        self.assertEqual(result['subgraphs'], 1)
        self.assertEqual(result['nodes'], 2)
        self.assertEqual(result['edges'], 1)
        self.assertEqual(complexity._issues_for(result), [])

    def test_validate_cli_and_shipped_example_consistency(self):
        script = str(SCRIPTS / 'complexity_check.py')
        example = ROOT / 'tools' / 'architecture-diagram-skill' / 'examples' / 'event-driven-system.md'
        blocks = complexity.analyze_mermaid(example.read_text(encoding='utf-8'))
        self.assertEqual((blocks[0]['nodes'], blocks[0]['edges'], blocks[0]['subgraphs']), (18, 20, 0))
        self.assertTrue(complexity._issues_for(blocks[0]))
        self.assertEqual((blocks[1]['nodes'], blocks[1]['edges'], blocks[1]['subgraphs']), (14, 16, 3))
        self.assertEqual(complexity._issues_for(blocks[1]), [])

        with tempfile.TemporaryDirectory() as tmp:
            ok_file = Path(tmp) / 'ok.md'
            ok_file.write_text('```mermaid\ngraph TD\n  A --> B\n```\n', encoding='utf-8')
            proc = subprocess.run([sys.executable, script, '--validate', str(ok_file)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(proc.returncode, 0, (proc.stdout or b'').decode('utf-8', 'replace') + (proc.stderr or b'').decode('utf-8', 'replace'))
            proc_bad = subprocess.run([sys.executable, script, '--validate', str(example)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(proc_bad.returncode, 1)


if __name__ == '__main__':
    unittest.main()
