"""APP_ENV=production refuses unsafe settings (backend/config.py production_problems)."""

from dataclasses import replace

from backend.config import production_problems, settings

SAFE = dict(app_env="production", auth_internal_secret="x" * 32,
            mongodb_db="intentbot_prod_app", seed_sample_projects=False)


def test_development_is_never_blocked():
    assert production_problems(replace(settings, app_env="development", auth_internal_secret="")) == []


def test_safe_production_settings_pass():
    assert production_problems(replace(settings, **SAFE)) == []


def test_each_unsafe_setting_is_reported():
    cases = {
        "auth_internal_secret": "short",
        "mongodb_db": "queryable_chatbot",
        "seed_sample_projects": True,
    }
    for field, value in cases.items():
        problems = production_problems(replace(settings, **{**SAFE, field: value}))
        assert len(problems) == 1, (field, problems)
