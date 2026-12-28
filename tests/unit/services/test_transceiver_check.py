"""Transceivers are judged by each module's own alarm thresholds."""
from __future__ import annotations

from app.parsers.plugins.get_gbic_details_hpe_fapi_parser import GetGbicDetailsHpeFapiParser
from app.parsers.plugins.get_gbic_details_ios_fapi_parser import GetGbicDetailsIosFapiParser
from app.parsers.plugins.get_gbic_details_nxos_fapi_parser import GetGbicDetailsNxosFapiParser
from app.services.device_data import _transceiver_row, transceiver_issues

NXOS = """Ethernet1/1
    transceiver is present
    type is 10Gbase-SR
    SFP Detail Diagnostics Information (internal calibration)
                       High Alarm  High Warn  Low Warn   Low Alarm
       Measurement     Threshold   Threshold  Threshold  Threshold
    Temperature  34.41 C      75.00 C     70.00 C    0.00 C     -5.00 C
    Voltage      3.22 V       3.63 V      3.46 V     3.13 V     2.97 V
    Current      9.89 mA      70.00 mA    68.00 mA   1.00 mA    2.00 mA
    Tx Power    -1.29 dBm     3.49 dBm    0.49 dBm  -8.19 dBm  -12.19 dBm
    Rx Power    -9.26 dBm     3.49 dBm    0.49 dBm  -14.40 dBm -18.38 dBm
"""

HPE = """GigabitEthernet1/0/1 transceiver diagnostic information:
The transceiver diagnostic information is as follows:
Current diagnostic parameters:
  Temp.(°C) Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
  36.43     3.31        6.13      -3.10           -2.50
Alarm thresholds:
          Temp.(°C) Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
  High    73        3.80        13.20     1.00           0.00
  Low     -3        2.81        1.00      -16.99         -9.50

GigabitEthernet1/0/2 transceiver diagnostic information:
The transceiver diagnostic information is as follows:
Current diagnostic parameters:
  Temp.(°C) Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
  35.00     3.30        6.10      -3.00           -2.30
"""

IOS = """Port       (Celsius)    (Volts)      (mA)       (dBm)     (dBm)
Gi1/0/1    32.7       3.28      6.1       -2.5       -3.1
Te1/1/1    30.1++     3.30      6.0       -2.0       -30.1--
Te1/1/2    30.1+      3.30      6.0       -2.0       -9.1-
"""


def test_nxos_takes_the_alarm_limits_from_the_threshold_table():
    [module] = GetGbicDetailsNxosFapiParser().parse(NXOS)

    assert (module.temperature, module.channels[0].rx_power) == (34.41, -9.26)
    assert (module.temperature_low, module.temperature_high) == (-5.0, 75.0)
    assert (module.voltage_low, module.voltage_high) == (2.97, 3.63)
    assert (module.tx_power_low, module.tx_power_high) == (-12.19, 3.49)
    assert (module.rx_power_low, module.rx_power_high) == (-18.38, 3.49)


def test_hpe_reads_thresholds_when_present_and_still_parses_without_them():
    with_limits, without = GetGbicDetailsHpeFapiParser().parse(HPE)

    assert (with_limits.temperature, with_limits.voltage) == (36.43, 3.31)
    assert (with_limits.channels[0].rx_power, with_limits.channels[0].tx_power) == (-3.1, -2.5)
    assert (with_limits.rx_power_low, with_limits.rx_power_high) == (-16.99, 1.0)
    assert (with_limits.tx_power_low, with_limits.tx_power_high) == (-9.5, 0.0)
    assert (with_limits.temperature_low, with_limits.temperature_high) == (-3.0, 73.0)

    assert without.temperature == 35.0
    assert without.rx_power_low is None


def test_hpe_threshold_columns_follow_the_header_order():
    swapped = HPE.replace(
        "          Temp.(°C) Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)",
        "          Temp.(°C) Voltage(V)  Bias(mA)  TX power(dBm)  RX power(dBm)",
    )
    module = GetGbicDetailsHpeFapiParser().parse(swapped)[0]
    assert (module.tx_power_low, module.tx_power_high) == (-16.99, 1.0)


def test_ios_keeps_the_alarm_flags_the_device_printed():
    ok, alarmed, warned = GetGbicDetailsIosFapiParser().parse(IOS)

    assert ok.device_alarm == ""
    assert alarmed.device_alarm == "溫度過高、Rx 過低"
    assert (alarmed.temperature, alarmed.channels[0].rx_power) == (30.1, -30.1)
    assert warned.device_alarm == ""  # 只到警告等級，不算告警


def row(**values):
    base = {
        "temperature": 35.0, "voltage": 3.3, "tx_power": -2.0, "rx_power": -5.0,
        "temperature_low": -5.0, "temperature_high": 75.0,
        "voltage_low": 2.97, "voltage_high": 3.63,
        "tx_power_low": -9.5, "tx_power_high": 0.5,
        "rx_power_low": -14.4, "rx_power_high": 0.5,
        "device_alarm": None,
    }
    return {**base, **values}


def test_within_its_own_limits_is_fine():
    assert transceiver_issues(row()) == []


def test_outside_its_own_limits_is_reported_with_the_limit():
    assert transceiver_issues(row(rx_power=-18.2)) == ["Rx 過低（-18.2，下限 -14.4）"]
    assert transceiver_issues(row(temperature=80.5, tx_power=1.0)) == [
        "溫度 過高（80.5，上限 75）", "Tx 過高（1，上限 0.5）",
    ]


def test_without_thresholds_or_alarm_info_there_is_no_verdict():
    snmp_only = {"temperature": 35.0, "voltage": 3.3, "tx_power": -2.0, "rx_power": -30.0}
    assert transceiver_issues(snmp_only) is None


def test_device_alarm_alone_is_enough_to_judge():
    assert transceiver_issues({"rx_power": -30.0, "device_alarm": ""}) == []
    assert transceiver_issues({"rx_power": -30.0, "device_alarm": "Rx 過低"}) == [
        "設備告警：Rx 過低",
    ]


def test_detail_row_folds_the_limits_into_one_check_column():
    shown = _transceiver_row({"interface_name": "Te1/1/1", **row(rx_power=-18.2)})
    assert shown == {
        "interface_name": "Te1/1/1", "temperature": 35.0, "voltage": 3.3,
        "tx_power": -2.0, "rx_power": -18.2, "check": "Rx 過低（-18.2，下限 -14.4）",
        # 判定用的門檻寫出來，對得回設備的輸出
        "thresholds": "溫度 -5～75；電壓 2.97～3.63；Tx -9.5～0.5；Rx -14.4～0.5",
    }
    assert _transceiver_row({"interface_name": "x", **row()})["check"] == "通過"
    assert _transceiver_row({"interface_name": "x", "rx_power": -3.0})["check"] is None
    assert _transceiver_row({"interface_name": "x", "rx_power": -3.0})["thresholds"] is None
    flagged = _transceiver_row({"interface_name": "x", "rx_power": -3.0, "device_alarm": ""})
    assert (flagged["thresholds"], flagged["check"]) == ("設備自己標示告警", "通過")
