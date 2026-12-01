import os

# UI tests run without showing windows. Must be set before Qt creates its application.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
