# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The settings: every mistake named, the precedence respected, machine tables applied."""

import tomllib

import pytest

from deskcheck import config
from deskcheck.config import ConfigError
from deskcheck.model import Level

LABEL = "0123456789abcdef"


def load(tmp_path, text, env=None, label=LABEL, overrides=None):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return config.load(env or {}, str(tmp_path), label, explicit=str(path), overrides=overrides)


def error_of(tmp_path, text, env=None):
    with pytest.raises(ConfigError) as caught:
        load(tmp_path, text, env)
    return str(caught.value)


def test_no_file_gives_the_defaults(tmp_path):
    cfg = config.load({}, str(tmp_path), None)
    assert cfg.file is None
    assert cfg["disks"]["warning_pct"] == 90


def test_an_unknown_key_is_named(tmp_path):
    assert "disks.warnign_pct: unknown setting" in error_of(tmp_path, "[disks]\nwarnign_pct = 85\n")


def test_an_unknown_section_is_named(tmp_path):
    assert "dsiks: unknown section" in error_of(tmp_path, "[dsiks]\nwarning_pct = 85\n")


def test_a_wrong_type_is_named(tmp_path):
    assert "disks.warning_pct: expected a number" in error_of(tmp_path, '[disks]\nwarning_pct = "90%"\n')
    assert "drives.enabled: expected true or false" in error_of(tmp_path, "[drives]\nenabled = 1\n")


def test_a_value_out_of_range_is_named(tmp_path):
    assert "disks.critical_pct: expected at most 100" in error_of(tmp_path, "[disks]\ncritical_pct = 120\n")


def test_thresholds_out_of_order_are_refused(tmp_path):
    assert "notice_pct ⩽ warning_pct ⩽ critical_pct" in error_of(tmp_path, "[disks]\nwarning_pct = 99\n")


def test_invalid_toml_is_refused_with_the_file_named(tmp_path):
    assert "not valid TOML" in error_of(tmp_path, "[disks\n")


def test_the_environment_overrides_the_file_and_options_override_both(tmp_path):
    cfg = load(tmp_path, "[disks]\nnotice_pct = 70\n", env={"DESKCHECK_DISKS__NOTICE_PCT": "75"})
    assert cfg["disks"]["notice_pct"] == 75
    cfg = load(tmp_path, "", env={"DESKCHECK_GENERAL__COLOR": "always"}, overrides={"general.color": "never"})
    assert cfg["general"]["color"] == "never"


def test_an_unknown_environment_variable_is_named(tmp_path):
    message = error_of(tmp_path, "", env={"DESKCHECK_DISKS__WARN_PCT": "85"})
    assert "DESKCHECK_DISKS__WARN_PCT: unknown setting disks.warn_pct" in message
    assert "DESKCHECK_NOPE" in error_of(tmp_path, "", env={"DESKCHECK_NOPE": "1"})


def test_the_table_of_this_machine_applies_and_others_are_only_checked(tmp_path):
    text = f'''
[disks]
warning_pct = 88
[machine.{LABEL}]
name = "home"
[machine.{LABEL}.disks]
warning_pct = 92
[machine.fedcba9876543210.disks]
warning_pct = 91
'''
    cfg = load(tmp_path, text)
    assert cfg["disks"]["warning_pct"] == 92 and cfg.machine_name == "home"
    other = load(tmp_path, text, label="1111111111111111")
    assert other["disks"]["warning_pct"] == 88
    assert "machine.fedcba9876543210.disks.warnig_pct" in error_of(
        tmp_path, text.replace("warning_pct = 91", "warnig_pct = 91"))


def test_a_machine_is_named_by_its_label_only(tmp_path):
    assert "16 hexadecimal digits" in error_of(tmp_path, "[machine.home.disks]\nwarning_pct = 92\n")


def test_known_findings_are_read_with_their_reason_level_and_date(tmp_path):
    cfg = load(tmp_path, '[[ack]]\nkey = "indexer.cloud:*"\nreason = "left on purpose"\n'
                         'level = "notice"\nuntil = 2027-06-30\n')
    ack = cfg.acks[0]
    assert ack.key == "indexer.cloud:*" and ack.level == Level.NOTICE and ack.until > 0
    assert "ack[1].reason: required" in error_of(tmp_path, '[[ack]]\nkey = "x"\n')


def test_clouds_and_backups_are_checked_like_the_rest(tmp_path):
    cfg = load(tmp_path, '[[cloud]]\nname = "Koofr"\nkind = "command"\nquota_command = ["drive-quota", "--json"]\n'
                         '[[backup]]\nname = "Library"\npath = "~/x/*.log"\n')
    assert cfg["cloud"][0]["quota_command"] == ["drive-quota", "--json"]
    assert cfg["backup"][0]["max_age_hours"] == 36
    assert "cloud[1].processes: expected a list of texts" in error_of(
        tmp_path, '[[cloud]]\nname = "X"\nprocesses = "x"\n')
    assert "backup[1]: give a path or a command" in error_of(tmp_path, '[[backup]]\nname = "X"\n')


def test_the_printed_settings_read_back_to_the_same_values(tmp_path):
    cfg = load(tmp_path, '[disks]\nwarning_pct = 91.5\n[[keep]]\npath = "~/.cache/big"\nnote = "kept\\twith\\rtab"\n')
    text = config.dump(cfg.values)
    tomllib.loads(text)
    again = load(tmp_path, text)
    assert again.values == cfg.values


def test_load_thresholds_out_of_order_are_refused(tmp_path):
    err = error_of(tmp_path, "[system]\nload_notice_per_core = 4.0\nload_warning_per_core = 2.0\n")
    assert "load_notice_per_core" in err and "load_warning_per_core" in err


def test_the_example_settings_file_changes_nothing_and_every_example_in_it_is_valid(tmp_path):
    import re
    from importlib.resources import files
    example = files("deskcheck").joinpath("config.example.toml").read_text()
    assert load(tmp_path, example).values == config.defaults()
    active = "\n".join(re.sub(r"^# (?=\[|\w+ = )", "", line) for line in example.splitlines())
    cfg = load(tmp_path, active)
    assert [c["name"] for c in cfg["cloud"]] == ["Koofr", "Nextcloud at work"]
    assert cfg.acks[0].key == "indexer.cloud:*"
