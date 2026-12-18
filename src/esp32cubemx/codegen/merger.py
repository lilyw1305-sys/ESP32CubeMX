"""Lossless, fail-closed parsing of standalone user code markers."""
import re

_MARK = re.compile(r"^[ \t]*(?:/\*[ \t]*USER CODE (BEGIN|END)[ \t]+([A-Za-z0-9_]+)[ \t]*\*/|#[ \t]*USER CODE (BEGIN|END)[ \t]+([A-Za-z0-9_]+))[ \t]*(?:\r?\n|\r|$)", re.M)

class UserCodeMerger:
    def _spans(self, content):
        spans = {}
        active = None
        for match in _MARK.finditer(content):
            kind = match[1] or match[3]
            tag = match[2] or match[4]
            if kind == "BEGIN":
                if active is not None or tag in spans:
                    raise ValueError(f"Duplicate or nested USER CODE marker: {tag}")
                active = (tag, match.end(), bool(match[1]))
            else:
                if active is None or active[0] != tag or active[2] != bool(match[1]):
                    raise ValueError(f"Unmatched USER CODE END: {tag}")
                spans[tag] = (active[1], match.start())
                active = None
        if active is not None:
            raise ValueError(f"Unclosed USER CODE block: {active[0]}")
        return spans

    def extract_blocks(self, content: str) -> dict[str, str]:
        return {tag: content[a:b] for tag, (a, b) in self._spans(content).items()}

    def merge(self, rendered: str, existing: str | None) -> tuple[str, list[str]]:
        if existing is None:
            return rendered, []
        blocks = self.extract_blocks(existing)
        spans = self._spans(rendered)
        missing = [tag for tag in blocks.keys() - spans.keys() if blocks[tag].strip()]
        if missing:
            raise ValueError(f"Regeneration would delete USER CODE blocks: {sorted(missing)}")
        preserved = [tag for tag in spans if tag in blocks and blocks[tag].strip()]
        for tag, (a, b) in reversed(tuple(spans.items())):
            if tag in blocks:
                rendered = rendered[:a] + blocks[tag] + rendered[b:]
        return rendered, preserved
