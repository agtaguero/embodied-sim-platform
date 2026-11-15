"""Markdown link checker: relative targets and heading anchors stay resolvable."""
import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_doc_links", ROOT / "scripts/dev/check_doc_links.py")
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


def test_slug_matches_github_style_for_mixed_headings():
    assert links.slug("Home 依赖收口与恢复（2026-11-03）") == "home-依赖收口与恢复2026-11-03"
    assert links.slug("旧测试退役与冻结数组共享（2026-11-13 后续决定）") == "旧测试退役与冻结数组共享2026-11-13-后续决定"
    assert links.slug("`runs/` 与 [API](x.md) 说明") == "runs-与-api-说明"


def test_reports_missing_files_and_anchors_but_ignores_code_and_urls(tmp_path):
    (tmp_path / "docs").mkdir()
    target = tmp_path / "docs/target.md"
    target.write_text("# 标题\n\n## 重复\n\n## 重复\n\n```text\n# 不是标题\n```\n")
    source = tmp_path / "docs/source.md"
    source.write_text("\n".join([
        "[ok](target.md#标题) [dup](target.md#重复-1) [self](#本页)",
        "[gone](missing.md) [bad anchor](target.md#不是标题)",
        "[outside](../../elsewhere.md) [web](https://example.com/x.md#y)",
        "`[inline](missing-inline.md)`",
        "```markdown",
        "[fenced](missing-fenced.md)",
        "```",
        "# 本页",
    ]))
    problems = links.check(tmp_path, [source, target])
    assert problems == [
        "docs/source.md:2: missing target: missing.md",
        "docs/source.md:2: missing anchor: target.md#不是标题",
        "docs/source.md:3: link leaves the repository: ../../elsewhere.md",
    ]


def test_repository_markdown_links_resolve():
    files = links.tracked_markdown(ROOT)
    assert files
    assert links.check(ROOT, files) == []


def test_every_document_is_listed_in_docs_navigation():
    docs = ROOT / "docs"
    navigation = docs / "README.md"
    listed, pending = set(), [navigation.resolve()]
    while pending:
        page = pending.pop()
        if page in listed:
            continue
        listed.add(page)
        for _, line in links.markdown_lines(page.read_text(encoding="utf-8")):
            for match in links.LINK.finditer(line):
                location = match.group(1).partition("#")[0]
                if location and not links.EXTERNAL.match(location):
                    target = (page.parent / location).resolve()
                    if target.is_relative_to(docs) and target.suffix == '.md' and target.is_file():
                        pending.append(target)
    documents = {path.resolve() for path in links.tracked_markdown(ROOT) if path.is_relative_to(docs)}
    assert sorted(str(path.relative_to(docs)) for path in documents - listed) == []
