#!/usr/bin/env python3
"""
Video Player Regolith Filter

Converts MP4 files into playable in-game video screens for Minecraft Bedrock Edition.
Uses flipbook textures and entity properties for frame-by-frame video playback.
"""

import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='[video_player] %(levelname)s: %(message)s'
)
logger = logging.getLogger(__name__)


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class VideoMetadata:
    """Metadata extracted from a video file."""
    duration: float  # seconds
    width: int
    height: int
    fps: float
    has_audio: bool
    codec: str = ""


@dataclass
class VideoConfig:
    """Configuration for processing a single video."""
    video_id: str
    input_path: Path
    resolution: int = 128
    fps: int = 20
    loop: bool = False
    max_texture_height: int = 4096
    include_audio: bool = True
    ticks_per_frame: int = 1


@dataclass
class ProcessedVideo:
    """Result of processing a video."""
    video_id: str
    chunks: int
    frames_per_chunk: int
    ticks_per_frame: int
    total_frames: int
    loop: bool
    has_audio: bool
    aspect_ratio: str  # "16x9", "4x3", "1x1"
    resolution: int
    sprite_sheets: List[Path] = field(default_factory=list)
    audio_path: Optional[Path] = None


# =============================================================================
# FFmpeg Utilities
# =============================================================================

class FFmpegProcessor:
    """Handles all FFmpeg operations for video processing."""

    def __init__(self, ffmpeg_path: Optional[str] = None, ffprobe_path: Optional[str] = None):
        self.ffmpeg = ffmpeg_path or self._find_executable("ffmpeg")
        self.ffprobe = ffprobe_path or self._find_executable("ffprobe")

        if not self.ffmpeg:
            raise RuntimeError("ffmpeg not found. Please install ffmpeg or specify ffmpeg_path in settings.")
        if not self.ffprobe:
            raise RuntimeError("ffprobe not found. Please install ffmpeg or specify ffprobe_path in settings.")

    def _find_executable(self, name: str) -> Optional[str]:
        """Find an executable in PATH."""
        result = shutil.which(name)
        if result:
            return result
        # Try common locations
        common_paths = [
            f"/usr/bin/{name}",
            f"/usr/local/bin/{name}",
            f"/opt/homebrew/bin/{name}",
        ]
        for path in common_paths:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return None

    def probe_video(self, video_path: Path) -> VideoMetadata:
        """Extract metadata from a video file using ffprobe."""
        cmd = [
            self.ffprobe,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(video_path)
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            data = json.loads(result.stdout)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"ffprobe failed for {video_path}: {e.stderr}")
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Failed to parse ffprobe output: {e}")

        # Find video stream
        video_stream = None
        has_audio = False

        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video" and video_stream is None:
                video_stream = stream
            elif stream.get("codec_type") == "audio":
                has_audio = True

        if not video_stream:
            raise RuntimeError(f"No video stream found in {video_path}")

        # Parse frame rate (can be "30/1" or "29.97")
        fps_str = video_stream.get("r_frame_rate", "30/1")
        if "/" in fps_str:
            num, den = fps_str.split("/")
            fps = float(num) / float(den)
        else:
            fps = float(fps_str)

        # Get duration from format or stream
        duration = float(data.get("format", {}).get("duration", 0))
        if duration == 0:
            duration = float(video_stream.get("duration", 0))

        return VideoMetadata(
            duration=duration,
            width=int(video_stream.get("width", 0)),
            height=int(video_stream.get("height", 0)),
            fps=fps,
            has_audio=has_audio,
            codec=video_stream.get("codec_name", "")
        )

    def extract_frames(
        self,
        video_path: Path,
        output_dir: Path,
        width: int,
        height: int,
        fps: int
    ) -> List[Path]:
        """Extract frames from video as PNG files."""
        output_dir.mkdir(parents=True, exist_ok=True)
        output_pattern = output_dir / "frame_%05d.png"

        cmd = [
            self.ffmpeg,
            "-i", str(video_path),
            "-vf", f"scale={width}:{height},fps={fps}",
            "-start_number", "0",
            "-y",
            str(output_pattern)
        ]

        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Frame extraction failed: {e.stderr.decode()}")

        # Collect extracted frames
        frames = sorted(output_dir.glob("frame_*.png"))
        logger.info(f"Extracted {len(frames)} frames from {video_path.name}")
        return frames

    def extract_audio(self, video_path: Path, output_path: Path) -> bool:
        """Extract audio from video as OGG file."""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            self.ffmpeg,
            "-i", str(video_path),
            "-vn",  # No video
            "-acodec", "libvorbis",
            "-q:a", "4",  # Quality level
            "-y",
            str(output_path)
        ]

        try:
            subprocess.run(cmd, capture_output=True, check=True)
            return True
        except subprocess.CalledProcessError as e:
            logger.warning(f"Audio extraction failed: {e.stderr.decode()}")
            return False


# =============================================================================
# Sprite Sheet Generator
# =============================================================================

class SpriteSheetGenerator:
    """Generates sprite sheet textures from video frames."""

    def __init__(self, max_texture_height: int = 4096):
        self.max_texture_height = max_texture_height

    def calculate_layout(self, frame_width: int, frame_height: int, total_frames: int) -> Tuple[int, int]:
        """Calculate frames per chunk and total chunks needed."""
        frames_per_chunk = self.max_texture_height // frame_height
        if frames_per_chunk < 1:
            frames_per_chunk = 1
            logger.warning(f"Frame height {frame_height} exceeds max texture height {self.max_texture_height}")

        chunks = math.ceil(total_frames / frames_per_chunk)
        return frames_per_chunk, chunks

    def generate_sprite_sheets(
        self,
        frames: List[Path],
        output_dir: Path,
        video_id: str,
        frame_width: int,
        frame_height: int
    ) -> List[Path]:
        """Generate vertical sprite sheet PNGs from frame images."""
        frames_per_chunk, num_chunks = self.calculate_layout(
            frame_width, frame_height, len(frames)
        )

        output_dir.mkdir(parents=True, exist_ok=True)
        sprite_sheets = []

        for chunk_idx in range(num_chunks):
            start_frame = chunk_idx * frames_per_chunk
            end_frame = min(start_frame + frames_per_chunk, len(frames))
            chunk_frames = frames[start_frame:end_frame]

            # Create sprite sheet (vertical strip)
            sheet_height = len(chunk_frames) * frame_height
            sprite_sheet = Image.new("RGBA", (frame_width, sheet_height), (0, 0, 0, 0))

            for i, frame_path in enumerate(chunk_frames):
                frame_img = Image.open(frame_path)
                # Ensure frame is correct size
                if frame_img.size != (frame_width, frame_height):
                    frame_img = frame_img.resize((frame_width, frame_height), Image.Resampling.LANCZOS)
                sprite_sheet.paste(frame_img, (0, i * frame_height))
                frame_img.close()

            output_path = output_dir / f"{video_id}_{chunk_idx}.png"
            sprite_sheet.save(output_path, "PNG")
            sprite_sheets.append(output_path)

            logger.debug(f"Generated sprite sheet: {output_path.name} ({len(chunk_frames)} frames)")

        logger.info(f"Generated {len(sprite_sheets)} sprite sheets for {video_id}")
        return sprite_sheets


# =============================================================================
# Resource Pack Generator
# =============================================================================

class ResourcePackGenerator:
    """Generates Minecraft Bedrock Resource Pack files."""

    def __init__(self, rp_path: Path):
        self.rp_path = rp_path

    def generate_flipbook_entries(self, videos: List[ProcessedVideo]) -> List[Dict[str, Any]]:
        """Generate flipbook texture entries for all video chunks."""
        entries = []
        for video in videos:
            for chunk_idx in range(video.chunks):
                entries.append({
                    "flipbook_texture": f"textures/video/{video.video_id}_{chunk_idx}",
                    "atlas_tile": f"video_{video.video_id}_{chunk_idx}",
                    "ticks_per_frame": video.ticks_per_frame,
                    "blend_frames": False
                })
        return entries

    def write_flipbook_textures(self, videos: List[ProcessedVideo]) -> None:
        """Write or update flipbook_textures.json."""
        flipbook_path = self.rp_path / "textures" / "flipbook_textures.json"
        flipbook_path.parent.mkdir(parents=True, exist_ok=True)

        # Load existing entries if file exists
        existing_entries = []
        if flipbook_path.exists():
            try:
                with open(flipbook_path, "r", encoding="utf-8") as f:
                    existing_entries = json.load(f)
            except (json.JSONDecodeError, IOError):
                existing_entries = []

        # Remove old video entries (those starting with textures/video/)
        video_ids = {v.video_id for v in videos}
        filtered_entries = [
            e for e in existing_entries
            if not (
                e.get("flipbook_texture", "").startswith("textures/video/") and
                any(e.get("flipbook_texture", "").startswith(f"textures/video/{vid}_") for vid in video_ids)
            )
        ]

        # Add new entries
        new_entries = self.generate_flipbook_entries(videos)
        filtered_entries.extend(new_entries)

        with open(flipbook_path, "w", encoding="utf-8") as f:
            json.dump(filtered_entries, f, indent=2)

        logger.info(f"Updated flipbook_textures.json with {len(new_entries)} entries")

    def write_entity_client(self, video: ProcessedVideo) -> None:
        """Write client entity definition."""
        entity_path = self.rp_path / "entity" / f"video_{video.video_id}.entity.json"
        entity_path.parent.mkdir(parents=True, exist_ok=True)

        # Build texture mapping
        textures = {}
        for chunk_idx in range(video.chunks):
            key = f"video_{video.video_id}_{chunk_idx}"
            textures[key] = f"textures/video/{video.video_id}_{chunk_idx}"

        entity_def = {
            "format_version": "1.10.0",
            "minecraft:client_entity": {
                "description": {
                    "identifier": f"video:{video.video_id}",
                    "textures": textures,
                    "geometry": {
                        "default": f"geometry.video_screen_{video.aspect_ratio}"
                    },
                    "render_controllers": [f"controller.render.video_{video.video_id}"],
                    "spawn_egg": {
                        "base_color": "#1a1a1a",
                        "overlay_color": "#4a90d9"
                    }
                }
            }
        }

        with open(entity_path, "w", encoding="utf-8") as f:
            json.dump(entity_def, f, indent=2)

        logger.debug(f"Wrote entity client: {entity_path.name}")

    def write_render_controller(self, video: ProcessedVideo) -> None:
        """Write render controller for video entity."""
        rc_path = self.rp_path / "render_controllers" / f"video_{video.video_id}.render_controllers.json"
        rc_path.parent.mkdir(parents=True, exist_ok=True)

        # Build texture array
        texture_array = [
            f"texture.video_{video.video_id}_{i}" for i in range(video.chunks)
        ]

        render_controller = {
            "format_version": "1.10.0",
            "render_controllers": {
                f"controller.render.video_{video.video_id}": {
                    "geometry": f"geometry.video_screen_{video.aspect_ratio}",
                    "materials": [["*", "entity_emissive_alpha"]],
                    "textures": ["array.chunks[query.property('video:chunk_index')]"],
                    "arrays": {
                        "textures": {
                            "array.chunks": texture_array
                        }
                    }
                }
            }
        }

        with open(rc_path, "w", encoding="utf-8") as f:
            json.dump(render_controller, f, indent=2)

        logger.debug(f"Wrote render controller: {rc_path.name}")

    def write_sound_definitions(self, videos: List[ProcessedVideo]) -> None:
        """Write or update sound_definitions.json for video audio."""
        audio_videos = [v for v in videos if v.has_audio]
        if not audio_videos:
            return

        sounds_path = self.rp_path / "sounds" / "sound_definitions.json"
        sounds_path.parent.mkdir(parents=True, exist_ok=True)

        # Load existing definitions
        existing_defs = {"format_version": "1.14.0", "sound_definitions": {}}
        if sounds_path.exists():
            try:
                with open(sounds_path, "r", encoding="utf-8") as f:
                    existing_defs = json.load(f)
            except (json.JSONDecodeError, IOError):
                pass

        sound_defs = existing_defs.get("sound_definitions", {})

        # Add video sound definitions
        for video in audio_videos:
            sound_id = f"video.{video.video_id}"
            sound_defs[sound_id] = {
                "category": "master",
                "sounds": [f"sounds/video/{video.video_id}"]
            }

        existing_defs["sound_definitions"] = sound_defs

        with open(sounds_path, "w", encoding="utf-8") as f:
            json.dump(existing_defs, f, indent=2)

        logger.info(f"Updated sound_definitions.json with {len(audio_videos)} video sounds")

    def copy_sprite_sheets(self, video: ProcessedVideo) -> None:
        """Copy sprite sheet PNGs to RP textures folder."""
        textures_dir = self.rp_path / "textures" / "video"
        textures_dir.mkdir(parents=True, exist_ok=True)

        for sprite_sheet in video.sprite_sheets:
            dest = textures_dir / sprite_sheet.name
            shutil.copy2(sprite_sheet, dest)

        logger.debug(f"Copied {len(video.sprite_sheets)} sprite sheets for {video.video_id}")

    def copy_audio(self, video: ProcessedVideo) -> None:
        """Copy audio file to RP sounds folder."""
        if not video.audio_path or not video.audio_path.exists():
            return

        audio_dir = self.rp_path / "sounds" / "video"
        audio_dir.mkdir(parents=True, exist_ok=True)

        dest = audio_dir / f"{video.video_id}.ogg"
        shutil.copy2(video.audio_path, dest)

        logger.debug(f"Copied audio for {video.video_id}")


# =============================================================================
# Behavior Pack Generator
# =============================================================================

class BehaviorPackGenerator:
    """Generates Minecraft Bedrock Behavior Pack files."""

    def __init__(self, bp_path: Path):
        self.bp_path = bp_path

    def write_entity_behavior(self, video: ProcessedVideo) -> None:
        """Write entity behavior definition."""
        entity_path = self.bp_path / "entities" / f"video_{video.video_id}.json"
        entity_path.parent.mkdir(parents=True, exist_ok=True)

        entity_def = {
            "format_version": "1.19.0",
            "minecraft:entity": {
                "description": {
                    "identifier": f"video:{video.video_id}",
                    "is_spawnable": True,
                    "is_summonable": True,
                    "properties": {
                        "video:chunk_index": {
                            "type": "int",
                            "default": 0,
                            "range": [0, max(0, video.chunks - 1)],
                            "client_sync": True
                        },
                        "video:playing": {
                            "type": "bool",
                            "default": False,
                            "client_sync": True
                        }
                    }
                },
                "components": {
                    "minecraft:physics": {
                        "has_collision": False,
                        "has_gravity": False
                    },
                    "minecraft:damage_sensor": {
                        "triggers": {
                            "deals_damage": False
                        }
                    },
                    "minecraft:pushable": {
                        "is_pushable": False,
                        "is_pushable_by_piston": False
                    },
                    "minecraft:knockback_resistance": {
                        "value": 1
                    }
                }
            }
        }

        with open(entity_path, "w", encoding="utf-8") as f:
            json.dump(entity_def, f, indent=2)

        logger.debug(f"Wrote entity behavior: {entity_path.name}")

    def write_video_player_script(self, videos: List[ProcessedVideo]) -> None:
        """Write the video player JavaScript module."""
        scripts_dir = self.bp_path / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)

        script_path = scripts_dir / "video_player.js"

        # Build registry entries
        registry_entries = []
        for video in videos:
            entry = {
                "entityType": f"video:{video.video_id}",
                "chunks": video.chunks,
                "framesPerChunk": video.frames_per_chunk,
                "ticksPerFrame": video.ticks_per_frame,
                "loop": video.loop,
                "hasAudio": video.has_audio,
                "audioEvent": f"video.{video.video_id}" if video.has_audio else None
            }
            registry_entries.append(f'  "{video.video_id}": {json.dumps(entry)}')

        registry_js = "{\n" + ",\n".join(registry_entries) + "\n}"

        script_content = f'''import {{ world, system }} from "@minecraft/server";

// Generated metadata for each video
const VIDEO_REGISTRY = {registry_js};

const activeInstances = new Map();

/**
 * Play a video at the specified location.
 * @param {{string}} videoId - The video identifier
 * @param {{{{x: number, y: number, z: number}}}} location - Spawn location
 * @param {{Dimension}} dimension - The dimension to spawn in
 * @param {{{{rotation?: number, onComplete?: Function}}}} options - Playback options
 * @returns {{string|null}} Instance ID or null if failed
 */
export function play(videoId, location, dimension, options = {{}}) {{
  const meta = VIDEO_REGISTRY[videoId];
  if (!meta) {{
    console.warn(`Unknown video: ${{videoId}}`);
    return null;
  }}

  const rotation = options.rotation ?? 0;
  const entity = dimension.spawnEntity(meta.entityType, location);
  entity.setRotation({{ x: 0, y: rotation }});
  entity.setProperty("video:chunk_index", 0);
  entity.setProperty("video:playing", true);

  const instance = {{
    id: entity.id,
    entity,
    meta,
    currentChunk: 0,
    ticksElapsed: 0,
    ticksPerChunk: meta.framesPerChunk * meta.ticksPerFrame,
    onComplete: options.onComplete ?? null
  }};

  activeInstances.set(entity.id, instance);

  // Trigger audio if present
  if (meta.hasAudio && meta.audioEvent) {{
    entity.dimension.playSound(meta.audioEvent, location);
  }}

  return entity.id;
}}

/**
 * Stop a specific video instance.
 * @param {{string}} instanceId - The instance ID to stop
 * @returns {{boolean}} Whether the instance was found and stopped
 */
export function stop(instanceId) {{
  const instance = activeInstances.get(instanceId);
  if (!instance) return false;

  try {{
    instance.entity.remove();
  }} catch (e) {{
    // Entity may already be gone
  }}
  activeInstances.delete(instanceId);
  return true;
}}

/**
 * Stop all playing video instances.
 */
export function stopAll() {{
  for (const [id] of activeInstances) {{
    stop(id);
  }}
}}

/**
 * Get information about a video.
 * @param {{string}} videoId - The video identifier
 * @returns {{object|null}} Video metadata or null if not found
 */
export function getVideoInfo(videoId) {{
  return VIDEO_REGISTRY[videoId] ?? null;
}}

/**
 * Get all available video IDs.
 * @returns {{string[]}} Array of video identifiers
 */
export function getAvailableVideos() {{
  return Object.keys(VIDEO_REGISTRY);
}}

// Main tick loop for video playback
system.runInterval(() => {{
  for (const [id, instance] of activeInstances) {{
    // Check entity still exists
    try {{
      if (!instance.entity.isValid()) {{
        activeInstances.delete(id);
        continue;
      }}
    }} catch (e) {{
      activeInstances.delete(id);
      continue;
    }}

    instance.ticksElapsed++;

    if (instance.ticksElapsed >= instance.ticksPerChunk) {{
      instance.ticksElapsed = 0;
      instance.currentChunk++;

      if (instance.currentChunk >= instance.meta.chunks) {{
        // Video complete
        if (instance.meta.loop) {{
          instance.currentChunk = 0;
          instance.entity.setProperty("video:chunk_index", 0);
          // Restart audio for loops
          if (instance.meta.hasAudio && instance.meta.audioEvent) {{
            instance.entity.dimension.playSound(
              instance.meta.audioEvent,
              instance.entity.location
            );
          }}
        }} else {{
          if (instance.onComplete) {{
            instance.onComplete(instance.id);
          }}
          instance.entity.remove();
          activeInstances.delete(id);
        }}
        continue;
      }}

      instance.entity.setProperty("video:chunk_index", instance.currentChunk);
    }}
  }}
}}, 1);

// Command interface via scriptevent
world.afterEvents.scriptEventReceive.subscribe((event) => {{
  if (event.id === "video:play") {{
    try {{
      const args = JSON.parse(event.message);
      const dimension = world.getDimension(args.dimension ?? "overworld");
      play(args.id, args.location, dimension, {{ rotation: args.rotation ?? 0 }});
    }} catch (e) {{
      console.error("video:play parse error:", e);
    }}
  }}

  if (event.id === "video:stop") {{
    try {{
      const args = JSON.parse(event.message);
      if (args.instanceId) {{
        stop(args.instanceId);
      }} else if (args.all) {{
        stopAll();
      }}
    }} catch (e) {{
      console.error("video:stop parse error:", e);
    }}
  }}

  if (event.id === "video:list") {{
    console.log("Available videos:", getAvailableVideos().join(", "));
  }}
}});
'''

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(script_content)

        logger.info(f"Wrote video_player.js with {len(videos)} video(s) registered")

    def update_manifest(self, videos: List[ProcessedVideo]) -> None:
        """Update or create manifest.json with script module."""
        manifest_path = self.bp_path / "manifest.json"

        # Load existing manifest or create new
        if manifest_path.exists():
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        else:
            manifest = {
                "format_version": 2,
                "header": {
                    "name": "Video Player BP",
                    "description": "Behavior pack with video playback functionality",
                    "uuid": str(uuid.uuid4()),
                    "version": [1, 0, 0],
                    "min_engine_version": [1, 19, 0]
                },
                "modules": []
            }

        # Ensure modules list exists
        if "modules" not in manifest:
            manifest["modules"] = []

        # Check for existing script module
        has_script_module = False
        for module in manifest["modules"]:
            if module.get("type") == "script":
                has_script_module = True
                # Update entry point if needed
                module["entry"] = "scripts/video_player.js"
                break

        # Add script module if not present
        if not has_script_module:
            manifest["modules"].append({
                "type": "script",
                "language": "javascript",
                "entry": "scripts/video_player.js",
                "uuid": str(uuid.uuid4()),
                "version": [1, 0, 0]
            })

        # Ensure data module exists
        has_data_module = False
        for module in manifest["modules"]:
            if module.get("type") == "data":
                has_data_module = True
                break

        if not has_data_module:
            manifest["modules"].insert(0, {
                "type": "data",
                "uuid": str(uuid.uuid4()),
                "version": [1, 0, 0]
            })

        # Ensure @minecraft/server dependency
        if "dependencies" not in manifest:
            manifest["dependencies"] = []

        has_server_dep = False
        for dep in manifest["dependencies"]:
            if dep.get("module_name") == "@minecraft/server":
                has_server_dep = True
                break

        if not has_server_dep:
            manifest["dependencies"].append({
                "module_name": "@minecraft/server",
                "version": "1.9.0"
            })

        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        logger.info("Updated BP manifest.json with script module")


# =============================================================================
# Geometry Generator
# =============================================================================

class GeometryGenerator:
    """Generates geometry files for video screen entities."""

    # Standard aspect ratios with dimensions
    ASPECT_RATIOS = {
        "16x9": (16, 9),
        "4x3": (4, 3),
        "1x1": (1, 1),
        "21x9": (21, 9),  # Ultrawide
        "9x16": (9, 16),  # Vertical/portrait
    }

    def __init__(self, rp_path: Path):
        self.rp_path = rp_path

    def detect_aspect_ratio(self, width: int, height: int) -> str:
        """Detect the closest standard aspect ratio."""
        ratio = width / height

        closest = "1x1"
        closest_diff = float("inf")

        for name, (w, h) in self.ASPECT_RATIOS.items():
            target_ratio = w / h
            diff = abs(ratio - target_ratio)
            if diff < closest_diff:
                closest_diff = diff
                closest = name

        return closest

    def write_geometry(self, aspect_ratio: str) -> None:
        """Write geometry file for the specified aspect ratio."""
        geo_dir = self.rp_path / "models" / "entity"
        geo_dir.mkdir(parents=True, exist_ok=True)

        geo_path = geo_dir / f"video_screen_{aspect_ratio}.geo.json"

        # Skip if already exists
        if geo_path.exists():
            return

        w, h = self.ASPECT_RATIOS.get(aspect_ratio, (1, 1))

        # Scale to reasonable in-game size (1 unit = 1 block)
        scale = 2.0  # Base scale factor
        half_width = (w / max(w, h)) * scale / 2
        half_height = (h / max(w, h)) * scale / 2

        # Create a flat quad facing -Z (north)
        geometry = {
            "format_version": "1.16.0",
            "minecraft:geometry": [
                {
                    "description": {
                        "identifier": f"geometry.video_screen_{aspect_ratio}",
                        "texture_width": 1,
                        "texture_height": 1,
                        "visible_bounds_width": w / max(w, h) * scale + 1,
                        "visible_bounds_height": h / max(w, h) * scale + 1,
                        "visible_bounds_offset": [0, 0, 0]
                    },
                    "bones": [
                        {
                            "name": "screen",
                            "pivot": [0, 0, 0],
                            "cubes": [
                                {
                                    "origin": [-half_width * 16, -half_height * 16, -0.5],
                                    "size": [half_width * 32, half_height * 32, 0.1],
                                    "uv": {
                                        "north": {"uv": [0, 0], "uv_size": [1, 1]},
                                        "south": {"uv": [0, 0], "uv_size": [1, 1]},
                                        "east": {"uv": [0, 0], "uv_size": [0, 0]},
                                        "west": {"uv": [0, 0], "uv_size": [0, 0]},
                                        "up": {"uv": [0, 0], "uv_size": [0, 0]},
                                        "down": {"uv": [0, 0], "uv_size": [0, 0]}
                                    }
                                }
                            ]
                        }
                    ]
                }
            ]
        }

        with open(geo_path, "w", encoding="utf-8") as f:
            json.dump(geometry, f, indent=2)

        logger.info(f"Created geometry: video_screen_{aspect_ratio}.geo.json")

    def ensure_all_geometries(self, videos: List[ProcessedVideo]) -> None:
        """Ensure all required geometry files exist."""
        aspect_ratios = set(v.aspect_ratio for v in videos)
        for ar in aspect_ratios:
            self.write_geometry(ar)


# =============================================================================
# Video Processor (Main Orchestrator)
# =============================================================================

class VideoProcessor:
    """Main orchestrator for video processing pipeline."""

    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings
        self.defaults = settings.get("defaults", {})

        self.ffmpeg = FFmpegProcessor(
            ffmpeg_path=settings.get("ffmpeg_path"),
            ffprobe_path=settings.get("ffprobe_path")
        )

        self.sprite_generator = SpriteSheetGenerator(
            max_texture_height=self.defaults.get("max_texture_height", 4096)
        )

        self.geometry_generator = GeometryGenerator(Path("RP"))
        self.rp_generator = ResourcePackGenerator(Path("RP"))
        self.bp_generator = BehaviorPackGenerator(Path("BP"))

        self.temp_dir = Path(tempfile.mkdtemp(prefix="video_player_"))

    def cleanup(self) -> None:
        """Clean up temporary files."""
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir)

    def get_video_config(self, video_path: Path, user_config: Dict[str, Any]) -> VideoConfig:
        """Build configuration for a video, merging defaults with user config."""
        video_id = self._sanitize_video_id(video_path.stem)
        video_specific = user_config.get("videos", {}).get(video_id, {})

        return VideoConfig(
            video_id=video_id,
            input_path=video_path,
            resolution=video_specific.get("resolution", self.defaults.get("resolution", 128)),
            fps=video_specific.get("fps", self.defaults.get("fps", 20)),
            loop=video_specific.get("loop", self.defaults.get("loop", False)),
            max_texture_height=video_specific.get(
                "max_texture_height",
                self.defaults.get("max_texture_height", 4096)
            ),
            include_audio=video_specific.get(
                "include_audio",
                self.defaults.get("include_audio", True)
            ),
            ticks_per_frame=video_specific.get(
                "ticks_per_frame",
                self.defaults.get("ticks_per_frame", 1)
            )
        )

    def _sanitize_video_id(self, name: str) -> str:
        """Sanitize video filename to valid identifier."""
        # Replace non-alphanumeric with underscores
        sanitized = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        # Ensure starts with letter
        if sanitized and sanitized[0].isdigit():
            sanitized = "video_" + sanitized
        return sanitized.lower()

    def process_video(self, config: VideoConfig) -> ProcessedVideo:
        """Process a single video through the entire pipeline."""
        logger.info(f"Processing video: {config.video_id}")

        # 1. Probe video for metadata
        metadata = self.ffmpeg.probe_video(config.input_path)
        logger.debug(f"Video info: {metadata.width}x{metadata.height} @ {metadata.fps:.2f}fps, {metadata.duration:.2f}s")

        # 2. Calculate output parameters
        output_fps = min(config.fps, int(metadata.fps))
        ticks_per_frame = max(1, round(20 / output_fps))

        # Calculate output resolution maintaining aspect ratio
        aspect = metadata.width / metadata.height
        if aspect >= 1:  # Landscape or square
            out_width = config.resolution
            out_height = int(config.resolution / aspect)
        else:  # Portrait
            out_height = config.resolution
            out_width = int(config.resolution * aspect)

        # Ensure dimensions are even (required by some codecs)
        out_width = out_width + (out_width % 2)
        out_height = out_height + (out_height % 2)

        # Detect aspect ratio for geometry
        aspect_ratio = self.geometry_generator.detect_aspect_ratio(metadata.width, metadata.height)

        # 3. Extract frames
        frames_dir = self.temp_dir / config.video_id / "frames"
        frames = self.ffmpeg.extract_frames(
            config.input_path,
            frames_dir,
            out_width,
            out_height,
            output_fps
        )

        if not frames:
            raise RuntimeError(f"No frames extracted from {config.input_path}")

        # 4. Calculate chunk layout
        frames_per_chunk, num_chunks = self.sprite_generator.calculate_layout(
            out_width, out_height, len(frames)
        )

        # 5. Generate sprite sheets
        sprites_dir = self.temp_dir / config.video_id / "sprites"
        sprite_sheets = self.sprite_generator.generate_sprite_sheets(
            frames,
            sprites_dir,
            config.video_id,
            out_width,
            out_height
        )

        # 6. Extract audio if requested and available
        audio_path = None
        has_audio = False
        if config.include_audio and metadata.has_audio:
            audio_dir = self.temp_dir / config.video_id / "audio"
            audio_dir.mkdir(parents=True, exist_ok=True)
            audio_path = audio_dir / f"{config.video_id}.ogg"
            has_audio = self.ffmpeg.extract_audio(config.input_path, audio_path)
            if has_audio:
                logger.info(f"Extracted audio for {config.video_id}")

        return ProcessedVideo(
            video_id=config.video_id,
            chunks=num_chunks,
            frames_per_chunk=frames_per_chunk,
            ticks_per_frame=ticks_per_frame,
            total_frames=len(frames),
            loop=config.loop,
            has_audio=has_audio,
            aspect_ratio=aspect_ratio,
            resolution=config.resolution,
            sprite_sheets=sprite_sheets,
            audio_path=audio_path if has_audio else None
        )

    def generate_pack_files(self, videos: List[ProcessedVideo]) -> None:
        """Generate all BP and RP files for processed videos."""
        # Ensure geometry files exist
        self.geometry_generator.ensure_all_geometries(videos)

        # Copy assets and generate RP files
        for video in videos:
            self.rp_generator.copy_sprite_sheets(video)
            self.rp_generator.write_entity_client(video)
            self.rp_generator.write_render_controller(video)
            if video.has_audio:
                self.rp_generator.copy_audio(video)

        self.rp_generator.write_flipbook_textures(videos)
        self.rp_generator.write_sound_definitions(videos)

        # Generate BP files
        for video in videos:
            self.bp_generator.write_entity_behavior(video)

        self.bp_generator.write_video_player_script(videos)
        self.bp_generator.update_manifest(videos)


# =============================================================================
# Settings Parser
# =============================================================================

def parse_settings() -> Dict[str, Any]:
    """Parse settings from command line argument."""
    try:
        if len(sys.argv) > 1:
            return json.loads(sys.argv[1])
        return {}
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse settings JSON: {e}")
        return {}


def load_user_config(config_path: Path) -> Dict[str, Any]:
    """Load user configuration from config.json."""
    if not config_path.exists():
        return {}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        logger.warning(f"Failed to load config from {config_path}: {e}")
        return {}


def discover_videos(input_path: Path, supported_formats: List[str]) -> List[Path]:
    """Discover video files in the input directory."""
    if not input_path.exists():
        logger.warning(f"Input path does not exist: {input_path}")
        return []

    videos = []
    for fmt in supported_formats:
        videos.extend(input_path.glob(f"*{fmt}"))
        videos.extend(input_path.glob(f"*{fmt.upper()}"))

    return sorted(videos)


# =============================================================================
# Main Entry Point
# =============================================================================

def main() -> None:
    """Main entry point for the video player filter."""
    try:
        settings = parse_settings()

        # Configure log level
        log_level = settings.get("log_level", "INFO").upper()
        logging.getLogger().setLevel(getattr(logging, log_level, logging.INFO))

        # Get paths
        input_path = Path(settings.get("input_path", "data/video_player/videos"))
        config_path = Path(settings.get("config_path", "data/video_player/config.json"))
        supported_formats = settings.get("supported_formats", [".mp4", ".webm", ".mov", ".avi", ".mkv"])

        # Merge settings with defaults
        defaults = settings.get("defaults", {})
        merged_settings = {**settings, "defaults": defaults}

        # Discover videos
        videos = discover_videos(input_path, supported_formats)

        if not videos:
            logger.info("No video files found to process")
            sys.exit(0)

        logger.info(f"Found {len(videos)} video(s) to process")

        # Load user config
        user_config = load_user_config(config_path)
        if user_config.get("defaults"):
            # Merge user defaults with settings defaults
            merged_settings["defaults"] = {**defaults, **user_config["defaults"]}

        # Initialize processor
        processor = VideoProcessor(merged_settings)

        try:
            # Process all videos
            processed_videos = []
            for video_path in videos:
                config = processor.get_video_config(video_path, user_config)
                processed = processor.process_video(config)
                processed_videos.append(processed)
                logger.info(f"Processed {processed.video_id}: {processed.total_frames} frames, {processed.chunks} chunks")

            # Generate pack files
            processor.generate_pack_files(processed_videos)

            logger.info(f"Successfully processed {len(processed_videos)} video(s)")

        finally:
            processor.cleanup()

        sys.exit(0)

    except Exception as e:
        logger.error(f"Fatal error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
