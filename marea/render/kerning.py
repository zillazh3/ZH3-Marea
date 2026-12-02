"""Pair kerning read from a font's GPOS table (skia-python draws glyphs but exposes no shaper)."""
from functools import lru_cache

from fontTools.ttLib import TTFont


class Kerning:
    def __init__(self, path):
        font = TTFont(str(path))
        self.units = font["head"].unitsPerEm
        self._names = font.getGlyphOrder()
        self._tables = []
        gpos = font["GPOS"].table
        lookups = {i for record in gpos.FeatureList.FeatureRecord if record.FeatureTag == "kern"
                   for i in record.Feature.LookupListIndex}
        for i in sorted(lookups):
            lookup = gpos.LookupList.Lookup[i]
            subtables = [s.ExtSubTable if lookup.LookupType == 9 else s for s in lookup.SubTable]
            kind = lookup.SubTable[0].ExtensionLookupType if lookup.LookupType == 9 else lookup.LookupType
            if kind == 2:  # pair adjustment
                self._tables.append([(s, {name: n for n, name in enumerate(s.Coverage.glyphs)}) for s in subtables])
        self.pair = lru_cache(maxsize=4096)(self._pair)

    def _pair(self, left: int, right: int) -> float:
        """Extra advance, in em, between two glyph ids."""
        if left >= len(self._names) or right >= len(self._names):
            return 0.0
        a, b, total = self._names[left], self._names[right], 0
        for subtables in self._tables:
            for table, coverage in subtables:  # within one lookup the first subtable that covers the pair wins
                if a not in coverage:
                    continue
                if table.Format == 1:
                    record = next((r for r in table.PairSet[coverage[a]].PairValueRecord if r.SecondGlyph == b), None)
                    if record is None:
                        continue
                    value = record.Value1
                else:
                    value = (table.Class1Record[table.ClassDef1.classDefs.get(a, 0)]
                             .Class2Record[table.ClassDef2.classDefs.get(b, 0)].Value1)
                total += getattr(value, "XAdvance", 0) if value is not None else 0
                break
        return total / self.units


@lru_cache(maxsize=4)
def load(path: str) -> Kerning:
    return Kerning(path)
