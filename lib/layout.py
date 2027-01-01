"""layout.py - which flash layout a firmware image is for.

RTLPlayground's own firmware has the standard one. Its image is 512 KB, with
the code of every bank in its place and the saved settings (config.txt) at the
end. An update waits behind it for the next start, which copies it. So the
chip has to have 1 MB, and there is no loader that could finish a copy which
the power cut short.

The fork's compact one is smaller, holds no settings and updates on a chip of
512 KB, with its loader. The fork builds both.
"""
SIZE = 0x80000		# a standard image's, and where an update waits
CONFIG, SECTOR = 0x70000, 0x1000		# the saved settings in it


def standard(image):
    """Whether the image, as bytes, is for the standard layout"""
    return len(image) == SIZE
