"""The real config.toml loads and every source in it can be built."""
import run as cli
from conftest import ROOT
from jobscout.filtering import KeywordFilter, check_filter
from jobscout.sources import REGISTRY


def config():
    return cli.load_config(str(ROOT / "config.toml"))


def test_filter_section_builds_a_filter():
    filt, filter_hash = cli.make_filter(config()["filter"])
    assert isinstance(filt, KeywordFilter) and filt.terms and len(filter_hash) == 12
    check_filter(config()["filter"])                   # and passes the rules for users' filters


def test_every_source_type_is_registered_and_constructible():
    for src in config()["sources"]:
        opts = {k: v for k, v in src.items() if k not in ("type", "enabled")}
        assert src["type"] in REGISTRY, f"unknown source type {src['type']!r}"
        REGISTRY[src["type"]](None, **opts)
