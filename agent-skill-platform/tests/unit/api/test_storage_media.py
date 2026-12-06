"""MIME type lookup."""

import pytest

from api.storage import media


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("report.html", "text/html"),
        ("notes.md", "text/markdown"),
        ("data.csv", "text/csv"),
        ("payload.json", "application/json"),
        ("image.png", "image/png"),
        ("photo.jpg", "image/jpeg"),
        ("photo.JPEG", "image/jpeg"),  # case-insensitive
        ("doc.pdf", "application/pdf"),
        ("deck.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
        ("deck.PPTX", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),  # case-insensitive
        ("transcript.txt", "text/plain"),
        ("unknown.xyz", "application/octet-stream"),
        ("noext", "application/octet-stream"),
    ],
)
def test_media_type_inference(filename, expected):
    assert media.media_type(filename) == expected


def test_default_media_type_constant_matches_fallback():
    assert media.media_type("anything.unknown") == media.DEFAULT_MEDIA_TYPE
