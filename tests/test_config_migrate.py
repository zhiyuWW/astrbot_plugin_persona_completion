# -*- coding: utf-8 -*-
"""配置漂移迁移（v62）测试：只改写「等于历史已知默认值」的保存值，用户自改值不动，重复跑幂等。"""
import asyncio
from types import SimpleNamespace

from core import config_migrate as CM


class FakeConfig(dict):
    """最小配置桩：dict 语义 + AstrBot 的 save_config_async 落盘计数。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saves = 0

    async def save_config_async(self):
        self.saves += 1


def make_config(saved_template, digest=300, injection=2000):
    return FakeConfig({"scene": {"instruction_template": saved_template, "digest_max_chars": digest},
                       "injection": {"max_chars": injection}})


def test_migrates_known_historical_defaults():
    """三个历史默认值（v56/v57/v58）与带 system-reminder 包裹的保存值都命中并改写为新默认。"""
    for old in CM.HISTORICAL_INSTRUCTIONS:
        for saved in (old, "<system-reminder>\n" + old + "\n</system-reminder>"):
            config = make_config(saved)
            changes = CM.migrate(config)
            assert config["scene"]["instruction_template"] == CM.DEFAULT_INSTRUCTION
            assert config["scene"]["digest_max_chars"] == 1000
            assert config["injection"]["max_chars"] == 5000
            assert len(changes) == 5, changes
            assert config["scene"]["enabled"] is False


def test_keeps_user_customized_values():
    """用户自己改过的模板与预算一律不动。"""
    config = make_config("我的自定义模板：先写【场景】再写【预想】", digest=350, injection=3000)
    config["scene"]["enabled"] = True
    assert CM.migrate(config) == []
    assert config["scene"]["instruction_template"].startswith("我的自定义")
    assert config["scene"]["enabled"] is True  # v68：自定义过模板 ⇒ 开关不动
    assert config["scene"]["digest_max_chars"] == 350
    assert config["injection"]["max_chars"] == 3000


def test_system_reminder_wrapper_only_is_kept():
    """只包了 system-reminder、内容却是用户自写的模板：不算历史默认，模板不动（预算仍可迁移）。"""
    config = make_config("<system-reminder>\n我自己的模板\n</system-reminder>")
    changes = CM.migrate(config)
    assert "我自己的模板" in config["scene"]["instruction_template"]
    assert "enabled" not in config["scene"]
    assert changes == ["scene.digest_max_chars：300 → 400", "scene.digest_max_chars：400 → 1000",
                       "injection.max_chars：2000 → 5000"]


def test_idempotent():
    """迁移后再跑无变化、不改值、不重复报告。"""
    config = make_config(CM.HISTORICAL_INSTRUCTIONS[-1])
    assert len(CM.migrate(config)) == 5
    assert CM.migrate(config) == []
    assert config["scene"]["instruction_template"] == CM.DEFAULT_INSTRUCTION
    assert config["scene"]["enabled"] is False


def test_missing_groups_or_empty_template_untouched():
    """缺分组 / 空模板（= 用默认）都不是命中条件。"""
    config = FakeConfig({"scene": {"instruction_template": ""}})
    assert CM.migrate(config) == []
    assert config["scene"]["instruction_template"] == ""
    assert CM.migrate(FakeConfig({})) == []


def test_initialize_entry_migrates_and_saves():
    """run()：迁移后调 save_config_async 落盘；无改动时不落盘。"""
    config = make_config(CM.HISTORICAL_INSTRUCTIONS[-1])
    plugin = SimpleNamespace(config=config, logger=None)
    assert asyncio.run(CM.run(plugin))
    assert config.saves == 1
    assert asyncio.run(CM.run(plugin)) == []
    assert config.saves == 1


def test_historical_defaults_are_the_git_versions():
    """历史默认值清单取自 git（v56/v57/v58，长度 204/236/291），新默认含中文四段。"""
    assert {len(item) for item in CM.HISTORICAL_INSTRUCTIONS} == {204, 236, 291}
    assert len(CM.DEFAULT_INSTRUCTION) == 338
    for mark in ("【场景】", "【意愿】", "【做法】", "【预想】"):
        assert mark in CM.DEFAULT_INSTRUCTION


def test_400_migrates_all_the_way_to_1000():
    """v63：真机保存的 400（v62 迁移产物）继续一路迁到 1000；300 链式迁到 1000；已 1000 不动。"""
    config = make_config("我的自定义模板", digest=400, injection=5000)
    assert CM.migrate(config) == ["scene.digest_max_chars：400 → 1000"]
    assert config["scene"]["digest_max_chars"] == 1000
    config = make_config("我的自定义模板", digest=300, injection=5000)
    assert CM.migrate(config) == ["scene.digest_max_chars：300 → 400",
                                  "scene.digest_max_chars：400 → 1000"]
    assert config["scene"]["digest_max_chars"] == 1000
    config = make_config("我的自定义模板", digest=1000, injection=5000)
    assert CM.migrate(config) == [] and config["scene"]["digest_max_chars"] == 1000


def test_flips_enabled_off_for_untouched_template():
    """v68：未自定义模板（缺键 / 当前默认 / 带 system-reminder 包裹的默认）⇒ scene.enabled 置 False。"""
    cases = (("缺键", {}),
             ("当前默认", {"instruction_template": CM.DEFAULT_INSTRUCTION}),
             ("包裹默认", {"instruction_template": "<system-reminder>\n" + CM.DEFAULT_INSTRUCTION}))
    for label, scene in cases:
        config = FakeConfig({"scene": dict(scene)})
        changes = CM.migrate(config)
        assert config["scene"]["enabled"] is False, label
        assert any("scene.enabled" in item for item in changes), label


def test_enabled_flip_idempotent_and_keeps_user_true_for_custom():
    """v68：已 False 不重复记；自定义模板时用户手动开的 true 不被改写。"""
    config = FakeConfig({"scene": {"instruction_template": CM.DEFAULT_INSTRUCTION, "enabled": True}})
    assert len(CM.migrate(config)) == 1
    assert config["scene"]["enabled"] is False
    assert CM.migrate(config) == []
    custom = FakeConfig({"scene": {"instruction_template": "自定义", "enabled": True}})
    assert CM.migrate(custom) == [] and custom["scene"]["enabled"] is True

