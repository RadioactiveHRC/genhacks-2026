"""Errors the API maps to HTTP status codes (413 / 422), and one that is ours, not the file's."""


class TwoFaceError(Exception):
    """Base class for input problems the caller can fix."""


class PDFTooLarge(TwoFaceError):
    """File is over the size cap (default 5 MB). API -> 413."""


class TooManyPages(TwoFaceError):
    """PDF has more pages than the cap (default 5). API -> 422."""


class NotAPDF(TwoFaceError):
    """Input could not be opened as a PDF. API -> 422."""


class PDFTooCostly(TwoFaceError):
    """Checking it takes more memory, time or answer than one upload gets (twoface/sandbox.py). API -> 422."""


class SettingError(ValueError):
    """Our own setup is wrong: a setting (an environment variable) has a value we do not
    know, or a program that a layer needs cannot be run.

    Not a TwoFaceError on purpose: the file is not at fault, so no upload should be told
    "422, fix your PDF". The API refuses to start instead.
    """
