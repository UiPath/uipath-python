import os

import pytest

from uipath._cli._utils._project_files import (
    UvConfigCredentialsError,
    reject_credentials_in_uv_config,
)


def _write(tmp_path, content: str) -> str:
    path = os.path.join(str(tmp_path), "uv.toml")
    with open(path, "w") as f:
        f.write(content)
    return path


@pytest.mark.parametrize(
    "content, redacted",
    [
        (
            'index-url = "https://user:pw@feed.example.com/simple"\n',
            "https://***@feed.example.com/simple",
        ),
        (
            'extra-index-url = ["https://pypi.org/simple", "https://tok@mirror.example.com/simple/"]\n',
            "https://***@mirror.example.com/simple/",
        ),
        (
            '[[index]]\nname = "private"\nurl = "https://svc:secret@feed.example.com/simple"\n',
            "https://***@feed.example.com/simple",
        ),
        (
            'find-links = ["https://:token@wheels.example.com/"]\n',
            "https://***@wheels.example.com/",
        ),
    ],
    ids=["index-url", "extra-index-url list", "index table", "find-links"],
)
def test_urls_with_userinfo_are_rejected_and_redacted(
    tmp_path, content: str, redacted: str
) -> None:
    path = _write(tmp_path, content)
    with pytest.raises(UvConfigCredentialsError) as info:
        reject_credentials_in_uv_config(path)
    message = str(info.value)
    assert redacted in message
    for secret in ("pw", "tok@", "secret", "token@"):
        assert secret not in message


@pytest.mark.parametrize(
    "content",
    [
        "",
        'exclude-newer = "2026-01-01T00:00:00Z"\nresolution = "lowest-direct"\n',
        '[[index]]\nname = "private"\nurl = "https://feed.example.com/simple"\nauthenticate = "always"\n',
        'index-url = "https://pypi.org/simple"\nkeyring-provider = "subprocess"\n',
    ],
    ids=["empty", "resolution settings", "index without userinfo", "keyring"],
)
def test_uv_toml_without_credentials_passes(tmp_path, content: str) -> None:
    reject_credentials_in_uv_config(_write(tmp_path, content))
