# Video Player Regolith Filter

Converts MP4 files into playable in-game video screens for Minecraft Bedrock Edition. The system uses flipbook textures and entity properties to achieve frame-by-frame video playback entirely within an add-on.

## How It Works

1. Place MP4 files in `data/video_player/videos/`
2. Run the Regolith build
3. Filter processes videos into sprite sheet textures
4. Outputs complete BP/RP with entities, textures, and scripts
5. In-game, spawn video entities and trigger playback via commands or Script API

### Technical Approach

Bedrock doesn't support runtime texture generation. The filter uses flipbook textures (auto-cycling sprite sheets) to animate video frames. Since flipbooks have texture size limits (~4096px), videos are split across multiple "chunks". A JavaScript script handles transitioning between chunks at the correct moments.

## Installation

Add to your Regolith `config.json`:

```json
{
  "filters": [
    {
      "filter": "video_player",
      "settings": {}
    }
  ]
}
```

### Requirements

- Python 3.8+
- FFmpeg (must be in PATH or configured in settings)
- Pillow (installed automatically via requirements.txt)

## Usage

### Adding Videos

1. Create the input directory: `data/video_player/videos/`
2. Place MP4 files (or other supported formats) in this directory
3. Optionally create `data/video_player/config.json` for per-video settings
4. Run `regolith run`

### Configuration

Create `data/video_player/config.json` to customize video processing:

```json
{
  "defaults": {
    "resolution": 128,
    "fps": 20,
    "loop": false,
    "max_texture_height": 4096,
    "include_audio": true
  },
  "videos": {
    "intro_cutscene": {
      "resolution": 256,
      "fps": 15,
      "loop": false
    },
    "tv_static": {
      "resolution": 64,
      "fps": 10,
      "loop": true,
      "include_audio": false
    }
  }
}
```

Videos not listed in `videos` use defaults. Video ID is derived from filename (without extension).

#### Configuration Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `resolution` | int | 128 | Output frame resolution (width for landscape, height for portrait) |
| `fps` | int | 20 | Target frames per second (capped to source fps) |
| `loop` | bool | false | Whether video loops continuously |
| `max_texture_height` | int | 4096 | Maximum sprite sheet height (adjust for mobile) |
| `include_audio` | bool | true | Extract and include audio track |
| `ticks_per_frame` | int | 1 | Game ticks per frame (higher = slower playback) |

### Playing Videos In-Game

#### Via Script Event Command

```
/scriptevent video:play {"id":"intro_cutscene","location":{"x":0,"y":64,"z":0},"dimension":"overworld","rotation":0}
```

Parameters:
- `id`: Video identifier (filename without extension)
- `location`: XYZ coordinates to spawn the video screen
- `dimension`: "overworld", "nether", or "the_end"
- `rotation`: Y-axis rotation in degrees (0 = north-facing)

#### Via Script API

```javascript
import { play, stop, stopAll, getAvailableVideos } from "./video_player.js";
import { world } from "@minecraft/server";

const overworld = world.getDimension("overworld");

// Play a video
const instanceId = play("intro_cutscene", { x: 0, y: 64, z: 0 }, overworld, {
  rotation: 90,
  onComplete: (id) => console.log("Video finished:", id)
});

// Stop a specific instance
stop(instanceId);

// Stop all playing videos
stopAll();

// List available videos
console.log("Videos:", getAvailableVideos());
```

#### Via Spawn Egg (Testing)

Each video entity gets a spawn egg. The entity spawns in a paused state; trigger playback via script event.

### Stopping Videos

```
/scriptevent video:stop {"instanceId":"entity_id_here"}
```

Or stop all:

```
/scriptevent video:stop {"all":true}
```

## Generated Files

For each processed video, the filter generates:

### Resource Pack (RP)

- `textures/video/{video_id}_{chunk}.png` - Sprite sheet for each chunk
- `textures/flipbook_textures.json` - Flipbook animation definitions
- `entity/video_{video_id}.entity.json` - Client entity definition
- `render_controllers/video_{video_id}.render_controllers.json` - Render controller
- `models/entity/video_screen_{aspect}.geo.json` - Screen geometry (shared)
- `sounds/video/{video_id}.ogg` - Audio track (if enabled)
- `sounds/sound_definitions.json` - Sound definitions (if audio enabled)

### Behavior Pack (BP)

- `entities/video_{video_id}.json` - Entity behavior definition
- `scripts/video_player.js` - Playback controller script
- `manifest.json` - Updated with script module

## Known Limitations

1. **Texture Size Limits** - Maximum ~4096px texture height on most devices, lower on some mobile. Large resolution + long video = many chunks = more memory.

2. **Audio Sync Drift** - Audio is fire-and-forget at video start. No mid-video sync correction. Keep videos short (<30 seconds) or accept drift.

3. **No Runtime Loading** - All videos must be present at build time. Cannot load arbitrary videos at runtime.

4. **Chunk Unloading** - If the entity's world chunk unloads during playback, state is lost. Video will be frozen or gone when chunk reloads.

5. **Performance** - Many simultaneous video screens may impact performance. Each flipbook uses GPU resources.

6. **No Pause/Resume** - Current design doesn't support pausing mid-video.

7. **Mobile Limits** - iOS/Android may have stricter texture limits than Windows. Test on target platforms.

## Supported Video Formats

- MP4 (recommended)
- WebM
- MOV
- AVI
- MKV

## Filter Settings

Settings can be passed via Regolith config:

```json
{
  "filter": "video_player",
  "settings": {
    "log_level": "INFO",
    "input_path": "data/video_player/videos",
    "config_path": "data/video_player/config.json",
    "ffmpeg_path": null,
    "ffprobe_path": null,
    "supported_formats": [".mp4", ".webm", ".mov", ".avi", ".mkv"],
    "defaults": {
      "resolution": 128,
      "fps": 20,
      "loop": false,
      "max_texture_height": 4096,
      "include_audio": true
    }
  }
}
```

## Troubleshooting

### FFmpeg not found

Ensure FFmpeg is installed and in your PATH:

```bash
# Check if ffmpeg is available
ffmpeg -version
ffprobe -version
```

Or specify paths in settings:

```json
{
  "settings": {
    "ffmpeg_path": "/usr/local/bin/ffmpeg",
    "ffprobe_path": "/usr/local/bin/ffprobe"
  }
}
```

### Video not playing

1. Check the video ID matches the filename (without extension)
2. Ensure the scriptevent JSON is valid
3. Check console for error messages
4. Verify the entity was spawned at the correct location

### Large texture warnings

Reduce resolution or max_texture_height for mobile compatibility:

```json
{
  "defaults": {
    "resolution": 64,
    "max_texture_height": 2048
  }
}
```

## Architecture

```
Video Input (.mp4)
       |
       v
  [FFprobe] --> Metadata (resolution, fps, duration, audio)
       |
       v
  [FFmpeg] --> Frame extraction (PNG sequence)
       |
       v
  [Pillow] --> Sprite sheet generation (vertical strips)
       |
       v
  [Generator] --> RP files (textures, flipbook, entity, render controller)
       |
       v
  [Generator] --> BP files (entity behavior, script with registry)
       |
       v
  Complete Add-on
```

## Future Enhancements (Not Yet Implemented)

- Pause/resume functionality
- Seek to timestamp
- Playback speed control
- Billboarding (screen always faces player)
- Distance-based LOD
- Streaming chunks (load next chunk just before needed)
- Audio re-sync at chunk boundaries
