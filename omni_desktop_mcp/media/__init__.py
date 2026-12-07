"""Media engine for Omni-Desktop Demo Studio.

Design borrowed from kajisho5/ffmpeg-skill (MIT): probe -> edit -> check -> look. Every export is
probed with ffprobe, checked against a platform preset, and summarised as a contact sheet so an
agent can verify the result instead of assuming it. Commands are built from typed options (no raw
filter strings from callers), run with timeouts, and never overwrite their own input.
"""
