import hashlib
import re
import sys
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "<!-- contribution-calendar:start -->"
END = "<!-- contribution-calendar:end -->"
THEMES = {
    "light": ("#59636e", "#09695e", ("#ebedf0", "#cce8e2", "#95cfc3", "#53a797", "#18776e")),
    "dark": ("#9198a1", "#89ebd5", ("#212830", "#234e48", "#367c70", "#55ad9b", "#73c7b6")),
}


class ContributionCalendar(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cells = {}
        self.tooltips = {}
        self.tooltip = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "td" and "ContributionCalendar-day" in attrs.get("class", "").split():
            self.cells[attrs["id"]] = (date.fromisoformat(attrs["data-date"]), int(attrs["data-level"]))
        elif tag == "tool-tip" and attrs.get("for") in self.cells:
            self.tooltip = attrs["for"]
            self.tooltips[self.tooltip] = []

    def handle_data(self, data):
        if self.tooltip is not None:
            self.tooltips[self.tooltip].append(data)

    def handle_endtag(self, tag):
        if tag == "tool-tip":
            self.tooltip = None

    def days(self):
        days = []
        for cell, (day, level) in self.cells.items():
            text = "".join(self.tooltips.get(cell, [])).strip()
            match = re.match(r"^(No|[\d,]+) contributions? on ", text)
            if not match or not 0 <= level <= 4:
                raise ValueError(f"Invalid contribution data for {day}")
            amount = match[1]
            count = 0 if amount == "No" else int(amount.replace(",", ""))
            days.append((day, level, count))
        days.sort()
        # GitHub can start the rolling year up to six days early to fill the first week.
        if not 365 <= len(days) <= 373 or any(
            (following[0] - current[0]).days != 1 for current, following in zip(days, days[1:])
        ):
            raise ValueError(f"Expected a complete rolling year of daily contributions, got {len(days)} cells")
        today = datetime.now(UTC).date()
        if (today - days[-1][0]).days > 1:
            raise ValueError(f"GitHub returned stale contribution data through {days[-1][0]}")
        return days


def render(directory, prefix, theme, days):
    muted, accent, palette = THEMES[theme]
    first = days[0][0].toordinal()
    sunday = first - first % 7
    columns = (days[-1][0].toordinal() - sunday) // 7 + 1
    width = 1200
    step, size = min(22, width // columns), 16
    left = (width - ((columns - 1) * step + size)) // 2
    canvas = Image.new("RGBA", (width, 193))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=19)
    path = []
    for day, level, _ in days:
        week, weekday = divmod(day.toordinal() - sunday, 7)
        x, y = left + week * step, 36 + weekday * step
        if day.day == 1:
            label = day.strftime("%b")
            label_x = min(x, width - font.getbbox(label)[2] - 4)
            draw.text((label_x, 8), label, font=font, fill=muted, anchor="lt")
        draw.rounded_rectangle((x, y, x + size, y + size), radius=4, fill=palette[level])
        path.append((week, weekday, x, y))
    canvas.save(directory / f"{prefix}-still-{theme}.png", optimize=True)

    path.sort(key=lambda cell: (cell[0], cell[1] if cell[0] % 2 == 0 else -cell[1]))
    frames = [canvas]
    for offset in range(1, len(path) + 6, 3):
        frame = canvas.copy()
        trail = ImageDraw.Draw(frame)
        for index in range(max(0, offset - 6), min(offset, len(path))):
            _, _, x, y = path[index]
            head = index == offset - 1
            trail.rounded_rectangle(
                (x - 2, y - 2, x + size + 2, y + size + 2), radius=5,
                outline=accent, width=3 if head else 1,
            )
        frames.append(frame)
    canvas.save(
        directory / f"{prefix}-motion-{theme}.png", save_all=True, append_images=frames[1:],
        duration=[900] + [65] * (len(frames) - 1), loop=0, disposal=0, blend=0, optimize=True,
    )


def update_profile(days):
    # Version image URLs so GitHub's cache cannot serve an old calendar after an update.
    calendar_levels = "\n".join(f"{day}:{level}" for day, level, _ in days).encode()
    version = hashlib.sha256(Path(__file__).read_bytes() + calendar_levels).hexdigest()[:12]
    prefix = f"activity-{version}"
    start, end = days[0][0], days[-1][0]
    total = sum(count for _, _, count in days)
    latest = next(((day, count) for day, _, count in reversed(days) if count), None)
    caption = f"{total:,} public contributions"
    if latest:
        day, count = latest
        caption += f" · Latest activity: {day:%b} {day.day}, {day.year} ({count:,})"
    block = f'''{BEGIN}
<picture>
  <source media="(prefers-reduced-motion: reduce) and (prefers-color-scheme: dark)" srcset="assets/{prefix}-still-dark.png">
  <source media="(prefers-reduced-motion: reduce)" srcset="assets/{prefix}-still-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="assets/{prefix}-motion-dark.png">
  <img src="assets/{prefix}-motion-light.png" alt="Public GitHub contribution calendar from {start} through {end}." width="100%">
</picture>

<sub>{caption}</sub>
{END}'''
    readme = ROOT / "README.md"
    original = readme.read_text(encoding="utf-8")
    if original.count(BEGIN) != 1 or original.count(END) != 1 or original.index(BEGIN) > original.index(END):
        raise ValueError("README must contain one contribution calendar block")
    updated = original[:original.index(BEGIN)] + block + original[original.index(END) + len(END):]
    assets = ROOT / "assets"
    missing = any(
        not (assets / f"{prefix}-{kind}-{theme}.png").is_file()
        for kind in ("still", "motion")
        for theme in THEMES
    )
    if missing:
        with TemporaryDirectory(dir=assets) as temporary:
            directory = Path(temporary)
            for theme in THEMES:
                render(directory, prefix, theme, days)
            for image in directory.glob("*.png"):
                image.replace(assets / image.name)
    if updated != original:
        readme.write_text(updated, encoding="utf-8")
    for image in assets.glob("activity-*.png"):
        if not image.name.startswith(f"{prefix}-"):
            image.unlink()
    print(f"GitHub public calendar: {start} to {end}, {total:,} contributions")


if __name__ == "__main__":
    calendar = ContributionCalendar()
    calendar.feed(Path(sys.argv[1]).read_text(encoding="utf-8"))
    update_profile(calendar.days())
