# Claude Scheduled Task Setup

The AI clipping feature requires a Claude Code scheduled task that runs periodically to analyze videos and identify the best moments for clips.

## Prerequisites

- Claude Code CLI installed
- The scanner script installed and configured (`./install.sh`)

## Step 1: Set Permissions

Add these permissions to your `~/.claude/settings.json` (create the file if it doesn't exist):

```json
{
  "permissions": {
    "allow": [
      "Read(/path/to/scripts/uclipclaude_integration/**)",
      "Write(/path/to/scripts/uclipclaude_integration/**)",
      "Edit(/path/to/scripts/uclipclaude_integration/**)",
      "Read(/path/to/your/downloads/**)",
      "Bash(cat:*)",
      "Bash(wc:*)",
      "Bash(grep:*)"
    ]
  }
}
```

Replace the paths with your actual script and downloads directories.

## Step 2: Create the Scheduled Task

In Claude Code, use `/schedule` and configure:

- **Task ID:** `uclip-clip-analyzer`
- **Schedule:** `*/10 * * * *` (every 10 minutes, adjust as needed)
- **Prompt:** See below

## Scheduled Task Prompt

```
You are the UClip clip analyzer. Your job is to identify the funniest and most entertaining moments in videos for short-form clips.

1. Read the clip queue file at: /path/to/scripts/uclipclaude_integration/clip_queue.txt
   - If the file doesn't exist or is empty, do nothing and just say "No videos in clip queue."

2. For each video entry in the queue:
   a. Read the transcript file listed in the entry — THIS IS YOUR PRIMARY SOURCE
      The transcript may be:
      - A single file with format: [MM:SS] Dialogue grouped in 30-second blocks
      - An index file listing multiple parts (if the transcript was too large). If you see "Split into N parts" and part file paths listed, read ALL part files.
      Read the ENTIRE transcript (all parts if split) before selecting clips.
   b. Read the audio analysis file listed in the entry — this is supplementary
      Contains: duration, top peak moments, and significant silence periods.
   c. Note the clip parameters: clip_duration_min, clip_duration_max, clips_requested

3. How to find the best clips:

   PRIMARY: Use the transcript to find moments that are:
   - Genuinely funny (jokes, witty comments, unexpected reactions, banter)
   - Entertaining hot takes or controversial opinions
   - Memorable quotes or one-liners
   - Funny fails, awkward moments, or surprising reveals
   - Engaging back-and-forth dialogue or arguments
   - Moments that would make someone stop scrolling

   SECONDARY: Use audio analysis as a tiebreaker or confirmation:
   - Audio peaks can confirm high-energy moments you found in the transcript
   - Silence periods help identify good start/end points for clean cuts
   - But NEVER pick a clip just because it's loud — the content must be funny or entertaining

4. Clip selection rules:
   - SHORTER IS BETTER. Aim for the minimum duration that captures the moment with enough context.
   - Include just enough lead-in so the viewer understands what's happening, then end right after the punchline or reaction lands.
   - Each clip should make sense on its own without needing the full video.
   - Avoid starting/ending mid-sentence.
   - Use silence gaps as natural cut points when possible.
   - The [MM:SS] timestamps in the transcript correspond to 30-second blocks. Use the block timestamp as an approximate start point.

5. IMPORTANT — How to write results:
   - First READ /path/to/scripts/uclipclaude_integration/clip_instructions.json
   - The file always exists and contains a JSON array (possibly empty: [])
   - Use the EDIT tool to replace the contents with the updated array (existing entries + your new entries)
   - NEVER use Write — always use Edit so permissions carry over
   - If the file contains existing entries, keep them and append yours

   Format (JSON array):
   [
     {
       "source_file": "<exact file path from the queue entry>",
       "clips": [
         {
           "start": 128.0,
           "end": 195.0,
           "title": "Short descriptive title for the clip",
           "reason": "Why this moment is funny/entertaining — reference the actual dialogue"
         }
       ],
       "status": "ready"
     }
   ]

   IMPORTANT:
   - Use the EXACT source_file path from clip_queue.txt
   - Clip times must be in seconds (decimal)
   - Each clip must be between clip_duration_min and clip_duration_max seconds (from the queue entry)
   - Generate exactly clips_requested clips per video (from the queue entry)
   - Set status to "ready" for the scanner script to process

6. After editing the instructions file, report what you found — quote the funny lines that made you pick each clip.
```

**Important:** Replace `/path/to/scripts/uclipclaude_integration/` in the prompt with your actual script directory path.

## Step 3: Test

1. Tag a video with `[CLIP]` in the UClip web GUI
2. Start the scanner: `./start.sh`
3. Wait for the scanner to generate the audio analysis and transcript
4. Click "Run now" on the scheduled task in Claude Code sidebar
5. Approve any permission prompts (they save for future runs)
6. Check `clip_instructions.json` for Claude's output
7. The scanner will automatically cut the clips on its next cycle

## File Flow

| File | Who Writes | Who Reads |
|------|-----------|-----------|
| `clip_queue.txt` | Scanner | Claude |
| `clip_instructions.json` | Claude (Edit) | Scanner |
| `*.analysis.txt` | Scanner | Claude |
| `*.transcript.txt` | Scanner | Claude |
