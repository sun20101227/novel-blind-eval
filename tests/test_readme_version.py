"""README 开头写的服务器版本必须和发布元数据一致，链接的发布说明必须存在。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReadmeVersionTest(unittest.TestCase):
    def test_readme_headline_matches_release_metadata(self):
        version = json.loads((ROOT / ".novel-blind-eval-release.json").read_text(encoding="utf-8"))["version"]
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        claimed = re.findall(r"服务器 \*\*(\d+\.\d+\.\d+)\*\*", readme)
        self.assertTrue(claimed, "README 开头缺少「服务器 **X.Y.Z**」版本说明")
        self.assertEqual(claimed[0], version, "发版时请同步更新 README 开头的版本说明")
        self.assertIn(f"docs/releases/server-v{version}.md", readme)

    def test_docs_index_lists_every_document(self):
        index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        missing = [p.name for p in sorted((ROOT / "docs").glob("*.md"))
                   if p.name != "README.md" and f"]({p.name})" not in index]
        self.assertEqual(missing, [], "新增文档请登记到 docs/README.md")


if __name__ == "__main__":
    unittest.main()
