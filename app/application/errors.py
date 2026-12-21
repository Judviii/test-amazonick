class NotFound(Exception):
    """The resource does not exist, or the caller may not know that it exists.

    Both cases get the same answer, so a caller cannot probe other companies.
    """
