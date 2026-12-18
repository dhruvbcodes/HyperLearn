import pytest

from tutor.notes.paths import content_hash, is_hash, validate_note_path, validate_vault_name


@pytest.mark.parametrize("path", ["a.md", "dir/sub/Note with spaces.md", "ünï/çode.md"])
def test_valid_paths(path):
    assert validate_note_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "a.txt",
        "/abs.md",
        "../up.md",
        "a/../b.md",
        "a/./b.md",
        "a//b.md",
        "a\\b.md",
        ".hidden.md",
        "dir/.obsidian/x.md",
        "nul\x00.md",
        "tab\t.md",
        "x" * 510 + ".md",
    ],
)
def test_invalid_paths(path):
    with pytest.raises(ValueError):
        validate_note_path(path)


def test_hash_is_sha256_of_utf8():
    assert content_hash("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert content_hash("é") != content_hash("e")
    assert is_hash(content_hash("x"))
    assert not is_hash("ABC") and not is_hash("0" * 63)


def test_vault_names():
    assert validate_vault_name("My vault_1.x-y") == "My vault_1.x-y"
    for bad in ["", " lead", "a/b", "x" * 65, "semi;colon"]:
        with pytest.raises(ValueError):
            validate_vault_name(bad)
