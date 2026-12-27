"""Device API output is tidied before any parser (or the AI) sees it."""
from __future__ import annotations

from app.fetchers.clean import clean

LINES = [
    "<SW-1>display transceiver diagnosis interface",
    "", "", "",
    "Ten-GigabitEthernet1/0/49 transceiver diagnostic information:",
    "  Temp(C)  Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)",
    "  38       3.29        6.10      -17.20         -2.10",
]
PADDED = "\n".join(line.ljust(500) for line in LINES) + "\n" * 80
TIDY = (
    "<SW-1>display transceiver diagnosis interface\n\n"
    "Ten-GigabitEthernet1/0/49 transceiver diagnostic information:\n"
    "  Temp(C)  Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)\n"
    "  38       3.29        6.10      -17.20         -2.10"
)


def test_padding_and_runs_of_blank_lines_go_but_columns_stay_aligned():
    assert clean(PADDED) == TIDY
    assert len(TIDY) < len(PADDED) / 10


def test_a_page_wrapped_in_pre_comes_out_as_the_same_text():
    page = (
        "<!DOCTYPE html><html><head><title>result</title><style>pre{margin:0}</style></head>"
        "<body><pre>" + PADDED.replace("<", "&lt;").replace(">", "&gt;") + "</pre></body></html>"
    )
    assert clean(page) == TIDY


def test_a_page_that_breaks_lines_with_br_and_pads_with_nbsp_comes_out_the_same():
    body = "<br>\n".join(
        line.replace("<SW-1>", "&lt;SW-1&gt;").replace(" ", "&nbsp;") for line in PADDED.split("\n")
    )
    assert clean(f"<html><body><div>{body}</div></body></html>") == TIDY
    assert clean(f"<html><body>{body.replace('<br>', '<br/>')}</body></html>") == TIDY


def test_the_device_prompt_is_not_mistaken_for_a_tag():
    raw = "<EDGE-SW-01>display version\n<EDGE-SW-01>\n"
    assert clean(raw) == "<EDGE-SW-01>display version\n<EDGE-SW-01>"
    assert clean("<pre>&lt;EDGE-SW-01&gt;display version</pre>") == "<EDGE-SW-01>display version"


def test_json_and_plain_cli_text_pass_through():
    assert clean('{"note": "a<br>b"}  ') == '{"note": "a<br>b"}  '
    acl = "interface GE1/0/1\n packet-filter 3001 inbound\n#"
    assert clean(acl + "\n") == acl
    assert clean("") == "" and clean(None) == ""  # type: ignore[arg-type]
