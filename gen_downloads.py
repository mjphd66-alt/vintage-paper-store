"""Refresh the public free sample page without copying or indexing paid files."""

from gen_site import sample_page, write


if __name__ == "__main__":
    write("download-00.html", sample_page())
