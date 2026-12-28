#!/usr/bin/env python3
"""
Mermaid 复杂度检查工具
统计 Mermaid 流程图中的节点数、边数与子图数。

用法:
    python complexity_check.py diagram.md
    python complexity_check.py --validate diagram.md
"""
import argparse
import re
import sys

ARROW_RE = re.compile(r'\s*(?:-->|-.->|==>)\s*(?:\|[^|]*\|)?\s*')
NODE_LABEL_RE = re.compile(r'\b([A-Za-z0-9_]+)(?:\[|\(|\{|\[\[)')
KEYWORDS = {
    'graph', 'flowchart', 'subgraph', 'end', 'class', 'classDef', 'style',
    'linkStyle', 'click', 'direction', 'TD', 'LR', 'RL', 'BT', 'TB',
}


def _strip_comment(line: str) -> str:
    return line.split('%%', 1)[0].strip()


def _leading_id(part: str):
    match = re.match(r'^([A-Za-z0-9_]+)', part)
    if not match:
        return None
    token = match.group(1)
    return None if token in KEYWORDS else token


def analyze_mermaid(content):
    """分析 Markdown 文本中的 Mermaid 流程图复杂度。"""
    mermaid_blocks = re.findall(r'```mermaid[^\S\n]*\r?\n(.*?)```', content, re.DOTALL)

    results = []
    for i, block in enumerate(mermaid_blocks):
        lines = block.strip().split('\n')

        nodes = set()
        edges = 0
        subgraphs = 0

        for raw_line in lines:
            line = _strip_comment(raw_line)
            if not line:
                continue
            if line.startswith('subgraph'):
                subgraphs += 1
                continue
            first = line.split()[0]
            if first in KEYWORDS and first not in {'graph', 'flowchart'}:
                continue

            for node_id in NODE_LABEL_RE.findall(line):
                if node_id not in KEYWORDS:
                    nodes.add(node_id)

            parts = ARROW_RE.split(line)
            if len(parts) > 1:
                edges += len(parts) - 1
                for part in parts:
                    endpoint = _leading_id(part)
                    if endpoint is not None:
                        nodes.add(endpoint)

        results.append({
            'block': i + 1,
            'nodes': len(nodes),
            'edges': edges,
            'subgraphs': subgraphs,
            'lines': len(lines),
        })

    return results


def _issues_for(r):
    issues = []
    if r['nodes'] > 15:
        issues.append('节点过多，建议拆图或抽象')
    if r['nodes'] > 7 and r['subgraphs'] == 0:
        issues.append('节点数>7且无子图分组，建议用 subgraph 分层')
    if r['edges'] > r['nodes'] * 2:
        issues.append('边数过多，可能存在网状耦合')
    return issues


def has_issues(results):
    return any(_issues_for(r) for r in results)


def print_report(results):
    """打印诊断报告"""
    print('=' * 50)
    print('Mermaid 复杂度诊断报告')
    print('=' * 50)

    for r in results:
        print(f"\n图 #{r['block']}:")
        print(f"  节点数: {r['nodes']} {'✅' if r['nodes'] <= 15 else '⚠️ 建议≤15'}")
        print(f"  边数:   {r['edges']}")
        print(f"  子图:   {r['subgraphs']}")
        print(f"  行数:   {r['lines']}")

        issues = _issues_for(r)
        if issues:
            print('  问题:')
            for issue in issues:
                print(f'    - {issue}')
        else:
            print('  ✅ 复杂度正常')

    print('\n' + '=' * 50)


def main():
    parser = argparse.ArgumentParser(description='Mermaid 复杂度检查')
    parser.add_argument('file', help='Markdown 文件路径')
    parser.add_argument('--validate', action='store_true', help='严格模式，有问题时退出码 1')
    args = parser.parse_args()

    try:
        with open(args.file, 'r', encoding='utf-8') as f:
            content = f.read()
    except FileNotFoundError:
        print(f'文件不存在: {args.file}')
        sys.exit(1)

    results = analyze_mermaid(content)
    if not results:
        print('未找到 mermaid 代码块')
        sys.exit(0)

    print_report(results)
    if args.validate and has_issues(results):
        sys.exit(1)


if __name__ == '__main__':
    main()
