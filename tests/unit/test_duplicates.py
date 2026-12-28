"""設備輸出裡重複的內容只算一次。"""
from __future__ import annotations

from app.parsers.plugins.get_version_hpe_fapi_parser import GetVersionHpeFapiParser
from app.parsers.protocols import AclData, VersionData, unique_items, unique_packages


def test_a_chassis_lists_the_same_images_once_per_module() -> None:
    raw = "\n".join(
        f"Active packages on slot {slot}:\n"
        "  flash:/X-CMW710-BOOT-R1P03.bin\n  flash:/X-CMW710-SYSTEM-R1P03.bin\n"
        "  flash:/X-CMW710-patch-R1P03H14.bin"
        for slot in range(1, 17)
    )
    (version,) = GetVersionHpeFapiParser().parse(raw)
    assert version.packages == [
        "flash:/X-CMW710-BOOT-R1P03.bin", "flash:/X-CMW710-SYSTEM-R1P03.bin",
        "flash:/X-CMW710-patch-R1P03H14.bin",
    ]


def test_packages_saved_before_this_are_read_without_repeats() -> None:
    assert unique_packages(["a.bin", "b.bin", "A.BIN", " b.bin ", ""]) == ["a.bin", "b.bin"]
    assert unique_packages(None) == []
    assert VersionData(packages=["a", "a"]).packages == ["a"]


def test_identical_items_are_kept_once_in_their_order() -> None:
    one = AclData(interface_name="GE1/0/1", acl_number="3001")
    two = AclData(interface_name="GE1/0/2", acl_number="3001")
    assert unique_items([one, two, one.model_copy(), two]) == [one, two]
