#!/usr/bin/env python3
"""Generate printable terrain-and-track STL models from IGC flight logs."""

import gzip
import math
import re
import urllib.request
from datetime import date
from pathlib import Path

import numpy as np
import trimesh
from manifold3d import Manifold, Mesh, OpType
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import map_coordinates, uniform_filter1d

ELEVATION_TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/skadi/{d}/{n}.hgt.gz"
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "monasans-medium.ttf"
PIXELS_PER_MM = 24
FONT_SUPERSAMPLE = 4


def parse_igc(content):
    points = []
    fixes_time = []
    pilot = ""
    flight_date = ""
    for line in content.splitlines():
        if line.startswith("H"):
            field, separator, value = line.partition(":")
            if separator and not pilot and (
                "PLT" in field.upper() or "PILOT" in field.upper()
            ):
                pilot = value.strip()
            date_match = re.search(r"DTE:?(\d{6,8})", line, re.IGNORECASE)
            if date_match:
                date_text = date_match.group(1)
                try:
                    if len(date_text) == 8:
                        parsed_date = date(int(date_text[4:]), int(date_text[2:4]), int(date_text[:2]))
                    else:
                        year = int(date_text[4:]) + (2000 if int(date_text[4:]) < 80 else 1900)
                        parsed_date = date(year, int(date_text[2:4]), int(date_text[:2]))
                    flight_date = parsed_date.strftime("%m/%d/%Y")
                except ValueError:
                    flight_date = ""
            continue
        if not line.startswith("B") or len(line) < 35 or line[24] != "A":
            continue
        try:
            time_seconds = (
                int(line[1:3]) * 3600 + int(line[3:5]) * 60 + int(line[5:7])
            )
            latitude = int(line[7:9]) + int(line[9:14]) / 60000
            longitude = int(line[15:18]) + int(line[18:23]) / 60000
            if line[14] == "S":
                latitude = -latitude
            if line[23] == "W":
                longitude = -longitude
            pressure_altitude, gps_altitude = int(line[25:30]), int(line[30:35])
        except ValueError:
            continue
        points.append((latitude, longitude, gps_altitude or pressure_altitude))
        fixes_time.append(time_seconds)

    if len(points) < 2:
        raise ValueError("O arquivo não contém pelo menos dois registros GPS válidos.")
    points = np.array(points, float)
    elapsed_seconds = 0
    previous_time = fixes_time[0]
    for current_time in fixes_time[1:]:
        if current_time < previous_time and previous_time - current_time > 12 * 3600:
            elapsed_seconds += 24 * 3600
        previous_time = current_time
    duration_seconds = max(0, elapsed_seconds + fixes_time[-1] - fixes_time[0])

    coordinates = np.radians(points[:, :2])
    latitude_delta = np.diff(coordinates[:, 0])
    longitude_delta = np.diff(coordinates[:, 1])
    haversine = (
        np.sin(latitude_delta / 2) ** 2
        + np.cos(coordinates[:-1, 0])
        * np.cos(coordinates[1:, 0])
        * np.sin(longitude_delta / 2) ** 2
    )
    distance_km = float(
        np.sum(6371.0088 * 2 * np.arctan2(np.sqrt(haversine), np.sqrt(1 - haversine)))
    )
    metadata = {
        "pilot": pilot,
        "date": flight_date,
        "duration": f"{duration_seconds // 3600:02d}:{duration_seconds % 3600 // 60:02d}",
        "distance": f"{distance_km:.1f} km",
    }
    return points, metadata


def read_igc_text(content):
    return parse_igc(content)[0]


def plaque_lines(metadata, options):
    if not options.get("enabled"):
        return []

    labels = {
        "pilot": "PILOTO",
        "date": "DATA",
        "duration": "TEMPO",
        "distance": "DISTÂNCIA",
    }
    lines = []
    selected_fields = options.get("fields", [])
    values = options.get("values", {})
    for key, label in labels.items():
        value = values.get(key, metadata.get(key, "")).strip()
        if key in selected_fields and value:
            lines.append(f"{label}: {value}")

    custom_text = options.get("custom_text", "").strip()
    if options.get("include_custom") and custom_text:
        lines.append(f"OUTRO: {custom_text}")
    return lines


def load_elevation_tile(latitude, longitude, folder):
    name = (
        f"{'N' if latitude >= 0 else 'S'}{abs(latitude):02d}"
        f"{'E' if longitude >= 0 else 'W'}{abs(longitude):03d}"
    )
    tile_path = folder / f"{name}.hgt"
    if not tile_path.exists():
        print(f"Downloading elevation data for {name}...")
        folder.mkdir(parents=True, exist_ok=True)
        url = ELEVATION_TILE_URL.format(d=name[:3], n=name)
        with urllib.request.urlopen(url, timeout=120) as response:
            tile_path.write_bytes(gzip.decompress(response.read()))
    elevation = np.fromfile(tile_path, ">i2")
    size = math.isqrt(elevation.size)
    elevation = elevation.reshape(size, size).astype(float)
    elevation[elevation < -1000] = np.nan
    if np.isnan(elevation).any():
        elevation[np.isnan(elevation)] = np.nanmin(elevation)
    return elevation


def elevation_at(latitude, longitude, folder, tiles):
    result = np.zeros(latitude.shape)
    tile_latitude = np.floor(latitude).astype(int)
    tile_longitude = np.floor(longitude).astype(int)
    for key in set(zip(tile_latitude.ravel(), tile_longitude.ravel())):
        if key not in tiles:
            tiles[key] = load_elevation_tile(int(key[0]), int(key[1]), folder)
        tile = tiles[key]
        mask = (tile_latitude == key[0]) & (tile_longitude == key[1])
        size = tile.shape[0] - 1
        rows = (key[0] + 1 - latitude[mask]) * size
        columns = (longitude[mask] - key[1]) * size
        result[mask] = map_coordinates(tile, [rows, columns], order=1, mode="nearest")
    return result


def create_terrain_solid(x, y, elevation):
    """Create a closed mesh with a relief top, flat bottom, and side walls."""
    rows, columns = elevation.shape
    top = np.c_[x.ravel(), y.ravel(), elevation.ravel()]
    bottom = top.copy()
    bottom[:, 2] = 0
    vertices = np.vstack([top, bottom])
    grid = np.arange(columns * rows).reshape(rows, columns)
    a = grid[:-1, :-1].ravel()
    b = grid[:-1, 1:].ravel()
    c = grid[1:, 1:].ravel()
    d = grid[1:, :-1].ravel()
    faces = np.vstack([np.c_[a, b, c], np.c_[a, c, d]])
    faces = [faces, faces[:, ::-1] + columns * rows]
    boundary = np.r_[
        grid[0, :], grid[1:, -1], grid[-1, -2::-1], grid[-2:0:-1, 0]
    ]
    p, q = boundary, np.roll(boundary, -1)
    faces.append(np.c_[p, p + columns * rows, q + columns * rows])
    faces.append(np.c_[p, q + columns * rows, q])
    return Manifold(Mesh(vertices.astype(np.float32), np.vstack(faces).astype(np.uint32)))


def simplify(points, tolerance):
    """Simplify a 3D path with the Ramer-Douglas-Peucker algorithm."""
    keep = np.zeros(len(points), bool)
    keep[[0, -1]] = True
    stack = [(0, len(points) - 1)]
    while stack:
        start, end = stack.pop()
        if end <= start + 1:
            continue
        segment = points[end] - points[start]
        offsets = points[start + 1 : end] - points[start]
        fraction = np.clip(offsets @ segment / max(segment @ segment, 1e-12), 0, 1)
        distances = np.linalg.norm(offsets - fraction[:, None] * segment, axis=1)
        farthest = int(distances.argmax())
        if distances[farthest] > tolerance:
            middle = farthest + start + 1
            keep[middle] = True
            stack += [(start, middle), (middle, end)]
    return points[keep]


def render_label_mask(text, max_width_mm, max_height_mm):
    font_size = round(max_height_mm * PIXELS_PER_MM * FONT_SUPERSAMPLE)
    font = ImageFont.truetype(str(FONT_PATH), font_size)
    bounds = font.getbbox(text)
    text_width = max(1, bounds[2] - bounds[0])
    text_height = max(1, bounds[3] - bounds[1])
    available_width = max_width_mm * PIXELS_PER_MM * FONT_SUPERSAMPLE - 4
    available_height = max_height_mm * PIXELS_PER_MM * FONT_SUPERSAMPLE - 4
    fit = min(1.0, available_width / text_width, available_height / text_height)
    if fit < 1:
        font_size = max(1, int(font_size * fit))
        font = ImageFont.truetype(str(FONT_PATH), font_size)
        bounds = font.getbbox(text)
        text_width = max(1, bounds[2] - bounds[0])
        text_height = max(1, bounds[3] - bounds[1])

    image = Image.new("L", (text_width + 4, text_height + 4), 0)
    ImageDraw.Draw(image).text(
        (2 - bounds[0], 2 - bounds[1]), text, font=font, fill=255
    )
    target_size = (
        max(1, round(image.width / FONT_SUPERSAMPLE)),
        max(1, round(image.height / FONT_SUPERSAMPLE)),
    )
    image = image.resize(target_size, Image.Resampling.LANCZOS).point(
        lambda value: 1 if value >= 128 else 0
    )
    return np.asarray(image, dtype=bool)


def add_embedded_text(solid, lines, model_width, model_depth, terrain_top):
    """Emboss Mona Sans lettering into the lower-right area of the terrain."""
    lines = [line.strip() for line in lines if line.strip()]
    if not lines:
        return solid

    max_width = model_width * 0.62
    available_height = min(model_depth * 0.4, 30)
    line_gap = 0.6
    max_line_height = min(
        2.4,
        (available_height - line_gap * (len(lines) - 1)) / len(lines),
    )
    if max_line_height <= 0:
        return solid

    masks = [
        render_label_mask(
            line,
            max_width,
            max_line_height,
        )
        for line in lines
    ]
    pixel_size = 1 / PIXELS_PER_MM
    mask_heights = [mask.shape[0] for mask in masks]
    block_height = sum(mask_heights) * pixel_size + line_gap * (len(lines) - 1)
    bottom = max(1.5, (model_depth - block_height) * 0.08)
    right = model_width - max(1.5, model_width * 0.025)
    rows, columns = terrain_top.shape
    pixel_runs = []
    cursor_y = bottom + block_height

    for mask, mask_height in zip(masks, mask_heights):
        cursor_y -= mask_height * pixel_size
        left = right - mask.shape[1] * pixel_size
        for row_index, row in enumerate(mask):
            active_columns = np.flatnonzero(row)
            if not active_columns.size:
                continue
            breaks = np.flatnonzero(np.diff(active_columns) > 1)
            run_starts = np.r_[0, breaks + 1]
            run_ends = np.r_[breaks + 1, active_columns.size]
            y = cursor_y + (mask_height - row_index - 1) * pixel_size
            for run_start, run_end in zip(run_starts, run_ends):
                first_column = int(active_columns[run_start])
                last_column = int(active_columns[run_end - 1]) + 1
                chunk_start = first_column
                max_chunk = max(1, round(2 * PIXELS_PER_MM))
                while chunk_start < last_column:
                    chunk_end = min(chunk_start + max_chunk, last_column)
                    x = left + chunk_start * pixel_size
                    width = (chunk_end - chunk_start) * pixel_size
                    sample_x = x + width / 2
                    sample_y = y + pixel_size / 2
                    grid_column = sample_x / model_width * (columns - 1)
                    grid_row = sample_y / model_depth * (rows - 1)
                    ground = map_coordinates(
                        terrain_top,
                        [[grid_row], [grid_column]],
                        order=1,
                        mode="nearest",
                    )[0]
                    pixel_runs.append(
                        Manifold.cube([width, pixel_size, 0.7]).translate(
                            [x, y, float(ground) - 0.18]
                        )
                    )
                    chunk_start = chunk_end
        cursor_y -= line_gap

    if not pixel_runs:
        return solid
    text_solid = Manifold.batch_boolean(pixel_runs, OpType.Add)
    return solid + text_solid


def create_track_solid(points, radius, base_thickness, support, clearance=0.0):
    track_radius = radius + clearance
    sphere = np.array(
        Manifold.sphere(track_radius, 16).to_mesh().vert_properties
    )[:, :3]
    parts = [
        Manifold.hull_points(np.vstack([sphere + start, sphere + end]))
        for start, end in zip(points[:-1], points[1:])
    ]
    if support == "curtain":
        half_width = max(0.8, radius) / 2 + clearance
        for start, end in zip(points[:-1], points[1:]):
            direction = end[:2] - start[:2]
            length = np.linalg.norm(direction)
            normal = (
                np.array([-direction[1], direction[0]]) / length * half_width
                if length > 1e-6
                else np.array([half_width, 0])
            )
            vertices = []
            for point in (start, end):
                for sign in (1, -1):
                    xy = point[:2] + sign * normal
                    vertices += [[*xy, point[2]], [*xy, base_thickness / 2]]
            if length > 1e-6:
                parts.append(Manifold.hull_points(np.array(vertices)))
    return Manifold.batch_boolean(parts, OpType.Add)


def generate_stl(
    flight,
    output_directory,
    *,
    elevation_cache="elevation",
    size=150,
    vertical_exaggeration=1.5,
    tube_diameter=2.0,
    base_thickness=4.0,
    margin=0.12,
    support="curtain",
    grid=500,
    plate_lines=(),
    fit_clearance_mm=0.2,
):
    """Generate terrain and matching flight-track STL parts."""
    if grid < 2:
        raise ValueError("The terrain grid must contain at least two samples.")
    if support not in ("curtain", "none"):
        raise ValueError("Support must be either 'curtain' or 'none'.")
    if size <= 0 or tube_diameter <= 0 or base_thickness <= 0:
        raise ValueError("Model size, track diameter, and base thickness must be positive.")
    if vertical_exaggeration <= 0 or margin < 0:
        raise ValueError("Vertical exaggeration must be positive and margin non-negative.")
    if fit_clearance_mm < 0:
        raise ValueError("Fit clearance must be non-negative.")

    latitude, longitude, altitude = flight.T
    center_latitude = (latitude.min() + latitude.max()) / 2
    center_longitude = (longitude.min() + longitude.max()) / 2
    meters_per_degree = 111_320.0
    longitude_scale = meters_per_degree * math.cos(math.radians(center_latitude))
    x, y = (longitude - center_longitude) * longitude_scale, (
        latitude - center_latitude
    ) * meters_per_degree
    margin = max(np.ptp(x), np.ptp(y), 1000) * margin
    x_min, x_max = x.min() - margin, x.max() + margin
    y_min, y_max = y.min() - margin, y.max() + margin
    scale = size / max(x_max - x_min, y_max - y_min)

    step = max(x_max - x_min, y_max - y_min) / (grid - 1)
    grid_x, grid_y = np.meshgrid(
        np.linspace(x_min, x_max, int((x_max - x_min) / step) + 1),
        np.linspace(y_min, y_max, int((y_max - y_min) / step) + 1),
    )
    elevation_folder, tiles = Path(elevation_cache), {}
    terrain_elevation = elevation_at(
        center_latitude + grid_y / meters_per_degree,
        center_longitude + grid_x / longitude_scale,
        elevation_folder,
        tiles,
    )
    minimum_elevation = terrain_elevation.min()

    def elevation_mm(meters):
        return base_thickness + (meters - minimum_elevation) * scale * vertical_exaggeration

    terrain = create_terrain_solid(
        (grid_x - x_min) * scale,
        (grid_y - y_min) * scale,
        elevation_mm(terrain_elevation),
    )

    # Smooth GPS noise, densify the track, and keep it above the terrain.
    points = np.c_[x, y, altitude]
    points = uniform_filter1d(points, 5, axis=0, mode="nearest")
    points = np.c_[
        (points[:, 0] - x_min) * scale,
        (points[:, 1] - y_min) * scale,
        elevation_mm(points[:, 2]),
    ]
    distance = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    interpolated_distance = np.linspace(0, distance[-1], int(distance[-1] / 0.3) + 2)
    points = np.c_[tuple(np.interp(interpolated_distance, distance, points[:, i])
                         for i in range(3))]
    ground = elevation_mm(
        elevation_at(
            center_latitude + (points[:, 1] / scale + y_min) / meters_per_degree,
            center_longitude + (points[:, 0] / scale + x_min) / longitude_scale,
            elevation_folder,
            tiles,
        )
    )
    radius = tube_diameter / 2
    points[:, 2] = np.maximum(points[:, 2], ground + 0.6 * radius)
    points = simplify(points, 0.25)

    print("Building the flight track and matching terrain recess...")
    track = create_track_solid(points, radius, base_thickness, support)
    track_recess = create_track_solid(
        points,
        radius,
        base_thickness,
        support,
        clearance=fit_clearance_mm,
    )

    model = terrain + track
    if plate_lines:
        model = add_embedded_text(
            model,
            plate_lines,
            (x_max - x_min) * scale,
            (y_max - y_min) * scale,
            elevation_mm(terrain_elevation),
        )
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    terrain_path = output_directory / "terrain.stl"
    track_path = output_directory / "track.stl"
    exported_parts = []
    for output_path, solid in (
        (terrain_path, model - track_recess),
        (track_path, track),
    ):
        mesh = solid.to_mesh()
        exported = trimesh.Trimesh(
            np.array(mesh.vert_properties)[:, :3],
            np.array(mesh.tri_verts),
            process=False,
        )
        exported.export(output_path)
        exported_parts.append(exported)

    combined_bounds = np.array([part.bounds for part in exported_parts])
    dimensions = (
        combined_bounds[:, 1, :].max(axis=0)
        - combined_bounds[:, 0, :].min(axis=0)
    )
    return {
        "dimensions_mm": [float(value) for value in dimensions],
        "watertight": all(part.is_watertight for part in exported_parts),
        "terrain_watertight": bool(exported_parts[0].is_watertight),
        "track_watertight": bool(exported_parts[1].is_watertight),
        "fix_count": int(len(flight)),
        "scale": float(scale),
        "vertical_exaggeration": float(vertical_exaggeration),
        "terrain_path": terrain_path,
        "track_path": track_path,
    }


