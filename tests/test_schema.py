"""Record schema、摘要重建、归一化助手。"""

from __future__ import annotations

import pytest

import litsearch


def test_reconstruct_abstract_orders_by_position():
    inv = {"grazing": [1], "Marine": [0], "bacteria": [2]}
    assert litsearch.providers.reconstruct_abstract(inv) == "Marine grazing bacteria"


def test_reconstruct_abstract_empty_inputs():
    assert litsearch.providers.reconstruct_abstract(None) is None
    assert litsearch.providers.reconstruct_abstract({}) is None


@pytest.mark.parametrize("raw,expected", [
    (None, None),
    ("", None),
    ("<p></p>", None),
    ("<jats:p></jats:p>", None),
    ("<jats:p>Marine protist &amp; bacteria</jats:p>", "Marine protist & bacteria"),
    ("<jats:title>Abstract</jats:title><jats:p>  two\n  lines </jats:p>", "Abstract two lines"),
    ("a &lt; b and c &gt; d", "a < b and c > d"),
    ("<italic>x</italic><sup>2</sup> &amp; y", "x2 & y"),
    ("<h4>Importance</h4><ul><li>Marine</li><li>bacteria</li></ul>", "Importance Marine bacteria"),
    ("&amp;lt;i&amp;gt;x&amp;lt;/i&amp;gt;", "<i>x</i>"),
])
def test_strip_jats_strips_markup_and_bounds_decoding(raw, expected):
    assert litsearch.providers.strip_jats(raw) == expected


def test_norm_title_drops_punctuation_and_case():
    assert litsearch.merge.norm_title("MARINE protist-grazing!") == "marineprotistgrazing"


def test_norm_title_none_when_nothing_remains():
    assert litsearch.merge.norm_title("---") is None
    assert litsearch.merge.norm_title(None) is None
    assert litsearch.merge.norm_title("") is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("10.1000/ABC", "10.1000/abc"),
        ("https://doi.org/10.1000/ABC", "10.1000/abc"),
        ("http://doi.org/10.1000/ABC", "10.1000/abc"),
        ("https://dx.doi.org/10.1000/ABC", "10.1000/abc"),
        ("doi:10.1000/ABC", "10.1000/abc"),
        ("  10.1000/ABC  ", "10.1000/abc"),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_norm_doi_variants(raw, expected):
    assert litsearch.merge.norm_doi(raw) == expected


def test_record_defaults_are_none_not_empty():
    """缺字段必须是 None/[]，否则 --min-citations 0 与合并行为会跨源不一致。"""
    rec = litsearch.Record()
    assert rec.doi is None
    assert rec.citation_count is None
    assert rec.is_open_access is None
    assert rec.relevance_score is None
    assert rec.authors == []
    assert rec.sources == []
    assert rec.abstract is None
