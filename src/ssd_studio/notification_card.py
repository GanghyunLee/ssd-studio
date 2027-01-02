"""Studio completion cards for the WinForms desktop host. Loaded only on Windows."""

from __future__ import annotations

from typing import Any

import clr  # pyright: ignore[reportMissingImports]

clr.AddReference("System.Drawing")  # pyright: ignore[reportAttributeAccessIssue]
from System import Int64, IntPtr  # noqa: E402  # pyright: ignore[reportMissingImports]
from System.Drawing import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    Bitmap,
    ColorTranslator,
    Font,
    FontStyle,
    Graphics,
    GraphicsUnit,
    Pen,
    RectangleF,
    SolidBrush,
    StringFormat,
    StringFormatFlags,
    StringTrimming,
)
from System.Drawing.Drawing2D import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    GraphicsPath,
    LineCap,
    SmoothingMode,
)
from System.Drawing.Text import TextRenderingHint  # noqa: E402  # pyright: ignore[reportMissingImports]

WIDTH, HEIGHT, GAP = 340, 52, 8
BUTTONS = {
    "open": (1, 1, 282, 50),
    "disable": (283, 14, 24, 24),
    "dismiss": (307, 14, 24, 24),
}

# AgentCompletions.css and tokens.css: raised, strong border, text, muted text, success, hover.
_COLORS = {
    "dark": ("#131619", "#353c44", "#e1e5e9", "#9aa3ad", "#6cc58a", "#21262b"),
    "light": ("#fbfbfc", "#c7ccd2", "#1b1f24", "#59636e", "#19723c", "#eceef1"),
}


def _rounded(x: float, y: float, w: float, h: float, radius: float) -> Any:
    path = GraphicsPath()
    diameter = radius * 2
    right, bottom = x + w - diameter, y + h - diameter
    for left, top, angle in ((x, y, 180), (right, y, 270), (right, bottom, 0), (x, bottom, 90)):
        path.AddArc(float(left), float(top), float(diameter), float(diameter), float(angle), 90.0)
    path.CloseFigure()
    return path


def _icons(g: Any, success: Any, muted: Any) -> None:
    with Pen(success, 1.4) as pen:
        pen.StartCap = pen.EndCap = LineCap.Round
        g.DrawEllipse(pen, 14.3, 10.3, 13.4, 13.4)
        g.DrawLine(pen, 18.3, 17.0, 20.3, 19.0)
        g.DrawLine(pen, 20.3, 19.0, 23.7, 15.4)
    with Pen(muted, 1.3) as pen:
        pen.StartCap = pen.EndCap = LineCap.Round
        # Bell off and close, centred in the two 24px buttons.
        g.DrawArc(pen, 291.5, 20.8, 7.0, 7.0, 240.0, 120.0)
        g.DrawLine(pen, 298.5, 24.3, 298.8, 27.0)
        g.DrawBezier(pen, 291.6, 24.0, 291.6, 27.5, 291.0, 28.0, 289.8, 29.5)
        g.DrawLine(pen, 289.8, 29.5, 298.5, 29.5)
        g.DrawArc(pen, 293.9, 30.0, 2.2, 2.0, 25.0, 130.0)
        g.DrawLine(pen, 289.2, 20.2, 300.8, 31.8)
        g.DrawLine(pen, 315.5, 22.5, 322.5, 29.5)
        g.DrawLine(pen, 315.5, 29.5, 322.5, 22.5)


def card(width: int, height: int, theme: str, heading: str, title: str, hot: str = "") -> Any:
    background, border, text, muted, success, hover = map(ColorTranslator.FromHtml, _COLORS[theme])
    bitmap = Bitmap(width, height)
    try:
        with Graphics.FromImage(bitmap) as g:
            g.ScaleTransform(width / WIDTH, height / HEIGHT)
            g.SmoothingMode = SmoothingMode.AntiAlias
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit
            g.Clear(background)
            with _rounded(0.5, 0.5, WIDTH - 1, HEIGHT - 1, 9.5) as outline, Pen(border, 1.0) as pen:
                g.DrawPath(pen, outline)
            if hot:
                radius = 9 if hot == "open" else 4
                with _rounded(*BUTTONS[hot], radius) as shape, SolidBrush(hover) as brush:
                    g.FillPath(brush, shape)
            _icons(g, success, muted)
            with StringFormat() as fmt:
                fmt.FormatFlags = StringFormatFlags.NoWrap
                fmt.Trimming = StringTrimming.EllipsisCharacter
                for line, color, style, y in (
                    (heading, text, FontStyle.Bold, 9),
                    (title, muted, FontStyle.Regular, 26),
                ):
                    with (
                        Font("Segoe UI", 12.0, style, GraphicsUnit.Pixel) as font,
                        SolidBrush(color) as ink,
                    ):
                        bounds = RectangleF(35, y, 236, 20)
                        g.DrawString(" ".join(line.split()), font, ink, bounds, fmt)
        return bitmap
    except Exception:
        bitmap.Dispose()
        raise


def paint(dc: int, bitmap: Any, x: int, y: int) -> None:
    with Graphics.FromHdc(IntPtr(Int64(dc))) as g:
        g.DrawImageUnscaled(bitmap, x, y)
