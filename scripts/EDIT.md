# Rebuild the hero

Run these commands from the repository root with ffmpeg on PATH and a
Python environment with NumPy and Playwright. The proof tool also uses
OpenCV. Install Chromium with `python -m playwright install chromium`.

    python scripts/render_edit.py b assets --hero

This is the same step used by record_demo.py. The 800 × 500 GIF shows
the full 57.5 seconds at 10 fps. The MP4 has 1600 × 1000 video at 30 fps
and a stereo score. See CREDITS.md for the sound sources.

## Compare the edits

    python scripts/render_edit.py all /tmp/ymir-edits
    for id in a b c; do
        python scripts/inspect_edit.py "$id" "/tmp/ymir-edits/$id.mp4"
    done

The edit list in edit.json uses absolute frames. The out frame belongs to
the next shot. A is Relay, B is Sprint and C is Drift. Each edit keeps the
same four actions. Different beat lengths, camera moves and scores change
how the actions feel. The older build_motion.py and motion.json reproduce
the earlier silent version.

The canvas in stage.html draws the demo using the bundled fonts. Every
handoff follows one badge through the cut. The central nine frames use
a constant screen velocity in pixels per frame. Hermite curves join the
start and landing. The tracking files record badge centres and dimensions.

The holds files count the fully visible interval after the ten-frame reveal
until the transition begins or the pointer moves. Each new message or
label group needs 30 frames plus 10.5 frames per word, rounded up.
These checks use scheduled times. Inspect the decoded sheets for occlusion
and the strips for continuity. Each strip contains six frames on either side,
a detail view and the aligned waveform. The proof files report the measured
displacement, correlation, RMS, integrated loudness and true peak after AAC.
