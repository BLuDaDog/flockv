// SPDX-License-Identifier: Apache-2.0
// Pure-DOM SVG Icon Registry (Lucide-style monochrome stroke="currentColor").
// Uses strictly document.createElementNS("http://www.w3.org/2000/svg", ...) with zero HTML parsing or data URIs.

const SVG_NS = "http://www.w3.org/2000/svg";

export const SVG_ICON_PATHS = {
  "message-square": [
    ["path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }]
  ],
  "folder": [
    ["path", { d: "M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z" }]
  ],
  "check-square": [
    ["path", { d: "m9 11 3 3L22 4" }],
    ["path", { d: "M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" }]
  ],
  "shield-check": [
    ["path", { d: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" }],
    ["path", { d: "m9 12 2 2 4-4" }]
  ],
  "git-branch": [
    ["line", { x1: "6", y1: "3", x2: "6", y2: "15" }],
    ["circle", { cx: "18", cy: "6", r: "3" }],
    ["circle", { cx: "6", cy: "18", r: "3" }],
    ["path", { d: "M18 9a9 9 0 0 1-9 9" }]
  ],
  "activity": [
    ["polyline", { points: "22 12 18 12 15 21 9 3 6 12 2 12" }]
  ],
  "code": [
    ["polyline", { points: "16 18 22 12 16 6" }],
    ["polyline", { points: "8 6 2 12 8 18" }]
  ],
  "database": [
    ["ellipse", { cx: "12", cy: "5", rx: "9", ry: "3" }],
    ["path", { d: "M3 5v14a9 3 0 0 0 18 0V5" }],
    ["path", { d: "M3 12a9 3 0 0 0 18 0" }]
  ],
  "layers": [
    ["polygon", { points: "12 2 2 7 12 12 22 7 12 2" }],
    ["polyline", { points: "2 17 12 22 22 17" }],
    ["polyline", { points: "2 12 12 17 22 12" }]
  ],
  "users": [
    ["path", { d: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" }],
    ["circle", { cx: "9", cy: "7", r: "4" }],
    ["path", { d: "M22 21v-2a4 4 0 0 0-3-3.87" }],
    ["path", { d: "M16 3.13a4 4 0 0 1 0 7.75" }]
  ],
  "sliders": [
    ["line", { x1: "4", y1: "21", x2: "4", y2: "14" }],
    ["line", { x1: "4", y1: "10", x2: "4", y2: "3" }],
    ["line", { x1: "12", y1: "21", x2: "12", y2: "12" }],
    ["line", { x1: "12", y1: "8", x2: "12", y2: "3" }],
    ["line", { x1: "20", y1: "21", x2: "20", y2: "16" }],
    ["line", { x1: "20", y1: "12", x2: "20", y2: "3" }],
    ["line", { x1: "2", y1: "14", x2: "6", y2: "14" }],
    ["line", { x1: "10", y1: "8", x2: "14", y2: "8" }],
    ["line", { x1: "18", y1: "16", x2: "22", y2: "16" }]
  ],
  "book-open": [
    ["path", { d: "M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" }],
    ["path", { d: "M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" }]
  ],
  "cpu": [
    ["rect", { x: "4", y: "4", width: "16", height: "16", rx: "2" }],
    ["rect", { x: "9", y: "9", width: "6", height: "6" }],
    ["line", { x1: "9", y1: "1", x2: "9", y2: "4" }],
    ["line", { x1: "15", y1: "1", x2: "15", y2: "4" }],
    ["line", { x1: "9", y1: "20", x2: "9", y2: "23" }],
    ["line", { x1: "15", y1: "20", x2: "15", y2: "23" }],
    ["line", { x1: "20", y1: "9", x2: "23", y2: "9" }],
    ["line", { x1: "20", y1: "14", x2: "23", y2: "14" }],
    ["line", { x1: "1", y1: "9", x2: "4", y2: "9" }],
    ["line", { x1: "1", y1: "14", x2: "4", y2: "14" }]
  ],
  "server": [
    ["rect", { x: "2", y: "2", width: "20", height: "8", rx: "2", ry: "2" }],
    ["rect", { x: "2", y: "14", width: "20", height: "8", rx: "2", ry: "2" }],
    ["line", { x1: "6", y1: "6", x2: "6.01", y2: "6" }],
    ["line", { x1: "6", y1: "18", x2: "6.01", y2: "18" }]
  ],
  "terminal": [
    ["polyline", { points: "4 17 10 11 4 5" }],
    ["line", { x1: "12", y1: "19", x2: "20", y2: "19" }]
  ],
  "key": [
    ["circle", { cx: "7.5", cy: "15.5", r: "5.5" }],
    ["path", { d: "m21 2-9.6 9.6" }],
    ["path", { d: "m15.5 7.5 3 3L22 7l-3-3" }]
  ],
  "package": [
    ["path", { d: "m16.5 9.4-9-5.19" }],
    ["path", { d: "M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" }],
    ["polyline", { points: "3.27 6.96 12 12.01 20.73 6.96" }],
    ["line", { x1: "12", y1: "22.08", x2: "12", y2: "12" }]
  ],
  "layout-grid": [
    ["rect", { x: "3", y: "3", width: "7", height: "7" }],
    ["rect", { x: "14", y: "3", width: "7", height: "7" }],
    ["rect", { x: "14", y: "14", width: "7", height: "7" }],
    ["rect", { x: "3", y: "14", width: "7", height: "7" }]
  ],
  "network": [
    ["rect", { x: "16", y: "16", width: "6", height: "6", rx: "1" }],
    ["rect", { x: "2", y: "16", width: "6", height: "6", rx: "1" }],
    ["rect", { x: "9", y: "2", width: "6", height: "6", rx: "1" }],
    ["path", { d: "M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3" }],
    ["path", { d: "M12 12V8" }]
  ],
  "file-text": [
    ["path", { d: "M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z" }],
    ["polyline", { points: "14 2 14 8 20 8" }],
    ["line", { x1: "16", y1: "13", x2: "8", y2: "13" }],
    ["line", { x1: "16", y1: "17", x2: "8", y2: "17" }],
    ["line", { x1: "10", y1: "9", x2: "8", y2: "9" }]
  ],
  "search": [
    ["circle", { cx: "11", cy: "11", r: "8" }],
    ["path", { d: "m21 21-4.3-4.3" }]
  ],
  "sun": [
    ["circle", { cx: "12", cy: "12", r: "4" }],
    ["path", { d: "M12 2v2" }],
    ["path", { d: "M12 20v2" }],
    ["path", { d: "m4.93 4.93 1.41 1.41" }],
    ["path", { d: "m17.66 17.66 1.41 1.41" }],
    ["path", { d: "M2 12h2" }],
    ["path", { d: "M20 12h2" }],
    ["path", { d: "m6.34 17.66-1.41 1.41" }],
    ["path", { d: "m19.07 4.93-1.41 1.41" }]
  ],
  "moon": [
    ["path", { d: "M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" }]
  ],
  "panel-left-close": [
    ["rect", { width: "18", height: "18", x: "3", y: "3", rx: "2" }],
    ["path", { d: "M9 3v18" }],
    ["path", { d: "m16 15-3-3 3-3" }]
  ],
  "panel-left-open": [
    ["rect", { width: "18", height: "18", x: "3", y: "3", rx: "2" }],
    ["path", { d: "M9 3v18" }],
    ["path", { d: "m14 9 3 3-3 3" }]
  ],
  "menu": [
    ["line", { x1: "4", y1: "12", x2: "20", y2: "12" }],
    ["line", { x1: "4", y1: "6", x2: "20", y2: "6" }],
    ["line", { x1: "4", y1: "18", x2: "20", y2: "18" }]
  ],
  "x": [
    ["path", { d: "M18 6 6 18" }],
    ["path", { d: "m6 6 12 12" }]
  ],
  "plus": [
    ["path", { d: "M5 12h14" }],
    ["path", { d: "M12 5v14" }]
  ],
  "trash": [
    ["path", { d: "M3 6h18" }],
    ["path", { d: "M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6" }],
    ["path", { d: "M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2" }]
  ],
  "edit": [
    ["path", { d: "M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" }],
    ["path", { d: "M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" }]
  ],
  "save": [
    ["path", { d: "M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z" }],
    ["polyline", { points: "17 21 17 13 7 13 7 21" }],
    ["polyline", { points: "7 3 7 8 15 8" }]
  ],
  "refresh-cw": [
    ["path", { d: "M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" }],
    ["path", { d: "M21 3v5h-5" }],
    ["path", { d: "M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" }],
    ["path", { d: "M8 16H3v5" }]
  ],
  "copy": [
    ["rect", { width: "14", height: "14", x: "8", y: "8", rx: "2", ry: "2" }],
    ["path", { d: "M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" }]
  ],
  "check": [
    ["polyline", { points: "20 6 9 17 4 12" }]
  ],
  "pin": [
    ["line", { x1: "12", y1: "17", x2: "12", y2: "22" }],
    ["path", { d: "M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z" }]
  ],
  "star": [
    ["polygon", { points: "12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" }]
  ],
  "bookmark": [
    ["path", { d: "m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z" }]
  ],
  "sparkles": [
    ["path", { d: "m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z" }]
  ],
  "wingman": [
    ["path", { d: "M3 13.5 C5.4 10.8 7.8 11.4 10.5 16.5 C13.2 11.2 16.4 8.2 21 6.5" }]
  ],
  "log-out": [
    ["path", { d: "M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" }],
    ["polyline", { points: "16 17 21 12 16 7" }],
    ["line", { x1: "21", y1: "12", x2: "9", y2: "12" }]
  ],
  "log-in": [
    ["path", { d: "M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4" }],
    ["polyline", { points: "10 17 15 12 10 7" }],
    ["line", { x1: "15", y1: "12", x2: "3", y2: "12" }]
  ],
  "lock": [
    ["rect", { width: "18", height: "11", x: "3", y: "11", rx: "2", ry: "2" }],
    ["path", { d: "M7 11V7a5 5 0 0 1 10 0v4" }]
  ],
  "unlock": [
    ["rect", { width: "18", height: "11", x: "3", y: "11", rx: "2", ry: "2" }],
    ["path", { d: "M7 11V7a5 5 0 0 1 9.9-1" }]
  ],
  "shield": [
    ["path", { d: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" }]
  ],
  "alert-triangle": [
    ["path", { d: "m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" }],
    ["line", { x1: "12", y1: "9", x2: "12", y2: "13" }],
    ["line", { x1: "12", y1: "17", x2: "12.01", y2: "17" }]
  ],
  "alert-circle": [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["line", { x1: "12", y1: "8", x2: "12", y2: "12" }],
    ["line", { x1: "12", y1: "16", x2: "12.01", y2: "16" }]
  ],
  "info": [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["line", { x1: "12", y1: "16", x2: "12", y2: "12" }],
    ["line", { x1: "12", y1: "8", x2: "12.01", y2: "8" }]
  ],
  "chevron-right": [
    ["polyline", { points: "9 18 15 12 9 6" }]
  ],
  "chevron-down": [
    ["polyline", { points: "6 9 12 15 18 9" }]
  ],
  "chevron-left": [
    ["polyline", { points: "15 18 9 12 15 6" }]
  ],
  "external-link": [
    ["path", { d: "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" }],
    ["polyline", { points: "15 3 21 3 21 9" }],
    ["line", { x1: "10", y1: "14", x2: "21", y2: "3" }]
  ],
  "download": [
    ["path", { d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" }],
    ["polyline", { points: "7 10 12 15 17 10" }],
    ["line", { x1: "12", y1: "15", x2: "12", y2: "3" }]
  ],
  "upload": [
    ["path", { d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" }],
    ["polyline", { points: "17 8 12 3 7 8" }],
    ["line", { x1: "12", y1: "3", x2: "12", y2: "15" }]
  ],
  "play": [
    ["polygon", { points: "5 3 19 12 5 21 5 3" }]
  ],
  "pause": [
    ["rect", { x: "6", y: "4", width: "4", height: "16" }],
    ["rect", { x: "14", y: "4", width: "4", height: "16" }]
  ],
  "square": [
    ["rect", { x: "3", y: "3", width: "18", height: "18", rx: "2" }]
  ],
  "send": [
    ["line", { x1: "22", y1: "2", x2: "11", y2: "13" }],
    ["polygon", { points: "22 2 15 22 11 13 2 9 22 2" }]
  ],
  "paperclip": [
    ["path", { d: "m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" }]
  ],
  "clock": [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["polyline", { points: "12 6 12 12 16 14" }]
  ],
  "calendar": [
    ["rect", { width: "18", height: "18", x: "3", y: "4", rx: "2", ry: "2" }],
    ["line", { x1: "16", y1: "2", x2: "16", y2: "6" }],
    ["line", { x1: "8", y1: "2", x2: "8", y2: "6" }],
    ["line", { x1: "3", y1: "10", x2: "21", y2: "10" }]
  ],
  "filter": [
    ["polygon", { points: "22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3" }]
  ],
  "more-vertical": [
    ["circle", { cx: "12", cy: "12", r: "1" }],
    ["circle", { cx: "12", cy: "5", r: "1" }],
    ["circle", { cx: "12", cy: "19", r: "1" }]
  ],
  "eye": [
    ["path", { d: "M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z" }],
    ["circle", { cx: "12", cy: "12", r: "3" }]
  ],
  "settings": [
    ["circle", { cx: "12", cy: "12", r: "3" }],
    ["path", { d: "M12 2v2" }],
    ["path", { d: "M12 20v2" }],
    ["path", { d: "m4.93 4.93 1.41 1.41" }],
    ["path", { d: "m17.66 17.66 1.41 1.41" }],
    ["path", { d: "M2 12h2" }],
    ["path", { d: "M20 12h2" }],
    ["path", { d: "m6.34 17.66-1.41 1.41" }],
    ["path", { d: "m19.07 4.93-1.41 1.41" }]
  ],
  "bug": [
    ["rect", { width: "8", height: "14", x: "8", y: "6", rx: "4" }],
    ["path", { d: "m19 7-3 2" }],
    ["path", { d: "m5 7 3 2" }],
    ["path", { d: "m19 19-3-2" }],
    ["path", { d: "m5 19 3-2" }],
    ["path", { d: "M20 13h-4" }],
    ["path", { d: "M4 13h4" }],
    ["path", { d: "m10 4 1 2" }],
    ["path", { d: "m14 4-1 2" }]
  ],
  "box": [
    ["path", { d: "M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" }],
    ["path", { d: "m3.3 7 8.7 5 8.7-5" }],
    ["path", { d: "M12 22V12" }]
  ],
  "bell": [
    ["path", { d: "M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" }],
    ["path", { d: "M10.3 21a1.94 1.94 0 0 0 3.4 0" }]
  ],
  "user": [
    ["path", { d: "M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" }],
    ["circle", { cx: "12", cy: "7", r: "4" }]
  ],
  "globe": [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["line", { x1: "2", y1: "12", x2: "22", y2: "12" }],
    ["path", { d: "M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" }]
  ],
  "home": [
    ["path", { d: "m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" }],
    ["polyline", { points: "9 22 9 12 15 12 15 22" }]
  ],
  "landmark": [
    ["line", { x1: "3", y1: "22", x2: "21", y2: "22" }],
    ["line", { x1: "6", y1: "18", x2: "6", y2: "11" }],
    ["line", { x1: "10", y1: "18", x2: "10", y2: "11" }],
    ["line", { x1: "14", y1: "18", x2: "14", y2: "11" }],
    ["line", { x1: "18", y1: "18", x2: "18", y2: "11" }],
    ["polygon", { points: "12 2 20 7 4 7" }]
  ],
  "newspaper": [
    ["path", { d: "M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2" }],
    ["path", { d: "M18 14h-8" }],
    ["path", { d: "M15 18h-5" }],
    ["path", { d: "M10 6h8v4h-8V6Z" }]
  ],
  "hash": [
    ["line", { x1: "4", y1: "9", x2: "20", y2: "9" }],
    ["line", { x1: "4", y1: "15", x2: "20", y2: "15" }],
    ["line", { x1: "10", y1: "3", x2: "8", y2: "21" }],
    ["line", { x1: "16", y1: "3", x2: "14", y2: "21" }]
  ],
  "arrow-left": [
    ["path", { d: "m12 19-7-7 7-7" }],
    ["path", { d: "M19 12H5" }]
  ],
  "maximize-2": [
    ["polyline", { points: "15 3 21 3 21 9" }],
    ["polyline", { points: "9 21 3 21 3 15" }],
    ["line", { x1: "21", y1: "3", x2: "14", y2: "10" }],
    ["line", { x1: "3", y1: "21", x2: "10", y2: "14" }]
  ],
  "minimize-2": [
    ["polyline", { points: "4 14 10 14 10 20" }],
    ["polyline", { points: "20 10 14 10 14 4" }],
    ["line", { x1: "14", y1: "10", x2: "21", y2: "3" }],
    ["line", { x1: "3", y1: "21", x2: "10", y2: "14" }]
  ],
  "wrench": [
    ["path", { d: "M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z" }]
  ],
  "zap": [
    ["polygon", { points: "13 2 3 14 12 14 11 22 21 10 12 10 13 2" }]
  ],
  "plug": [
    ["path", { d: "M12 22v-5" }],
    ["path", { d: "M9 8V2" }],
    ["path", { d: "M15 8V2" }],
    ["path", { d: "M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z" }]
  ],
  "cloud": [
    ["path", { d: "M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z" }]
  ],
  "table": [
    ["rect", { width: "18", height: "18", x: "3", y: "3", rx: "2" }],
    ["path", { d: "M3 9h18" }],
    ["path", { d: "M3 15h18" }],
    ["path", { d: "M12 3v18" }]
  ],
  "grid": [
    ["rect", { width: "18", height: "18", x: "3", y: "3", rx: "2" }],
    ["path", { d: "M3 9h18" }],
    ["path", { d: "M9 21V9" }]
  ],
  "zoom-in": [
    ["circle", { cx: "11", cy: "11", r: "8" }],
    ["line", { x1: "21", y1: "21", x2: "16.65", y2: "16.65" }],
    ["line", { x1: "11", y1: "8", x2: "11", y2: "14" }],
    ["line", { x1: "8", y1: "11", x2: "14", y2: "11" }]
  ],
  "zoom-out": [
    ["circle", { cx: "11", cy: "11", r: "8" }],
    ["line", { x1: "21", y1: "21", x2: "16.65", y2: "16.65" }],
    ["line", { x1: "8", y1: "11", x2: "14", y2: "11" }]
  ],
  "crosshair": [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["line", { x1: "22", y1: "12", x2: "18", y2: "12" }],
    ["line", { x1: "6", y1: "12", x2: "2", y2: "12" }],
    ["line", { x1: "12", y1: "6", x2: "12", y2: "2" }],
    ["line", { x1: "12", y1: "22", x2: "12", y2: "18" }]
  ],
  "chevron-up": [
    ["polyline", { points: "18 15 12 9 6 15" }]
  ],
  "arrow-up": [
    ["path", { d: "m5 12 7-7 7 7" }],
    ["path", { d: "M12 19V5" }]
  ],
  "arrow-down": [
    ["path", { d: "M12 5v14" }],
    ["path", { d: "m19 12-7 7-7-7" }]
  ],
  "shuffle": [
    ["polyline", { points: "16 3 21 3 21 8" }],
    ["line", { x1: "4", y1: "20", x2: "21", y2: "3" }],
    ["polyline", { points: "21 16 21 21 16 21" }],
    ["line", { x1: "15", y1: "15", x2: "21", y2: "21" }],
    ["line", { x1: "4", y1: "4", x2: "9", y2: "9" }]
  ],
  "share-2": [
    ["circle", { cx: "18", cy: "5", r: "3" }],
    ["circle", { cx: "6", cy: "12", r: "3" }],
    ["circle", { cx: "18", cy: "19", r: "3" }],
    ["line", { x1: "8.59", y1: "13.51", x2: "15.42", y2: "17.49" }],
    ["line", { x1: "15.41", y1: "6.51", x2: "8.59", y2: "10.49" }]
  ],
  "rotate-ccw": [
    ["path", { d: "M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" }],
    ["path", { d: "M3 3v5h5" }]
  ],
  "bar-chart-2": [
    ["line", { x1: "18", y1: "20", x2: "18", y2: "10" }],
    ["line", { x1: "12", y1: "20", x2: "12", y2: "4" }],
    ["line", { x1: "6", y1: "20", x2: "6", y2: "14" }]
  ],
  "printer": [
    ["polyline", { points: "6 9 6 2 18 2 18 9" }],
    ["path", { d: "M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" }],
    ["rect", { width: "12", height: "8", x: "6", y: "14" }]
  ]
};

export function createSvgIcon(name, opts = {}) {
  if (typeof document === "undefined" || typeof document.createElementNS !== "function") {
    return null;
  }
  const size = Number.isFinite(Number(opts.size)) ? Number(opts.size) : 16;
  const strokeWidth = Number.isFinite(Number(opts.strokeWidth)) ? Number(opts.strokeWidth) : 1.75;
  const shapes = SVG_ICON_PATHS[name] || SVG_ICON_PATHS["box"];

  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", String(strokeWidth));
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  if (opts.ariaLabel) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", String(opts.ariaLabel));
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  svg.setAttribute(
    "class",
    opts.className ? `flock-svg-icon ${String(opts.className)}` : "flock-svg-icon"
  );
  for (const [tag, attrs] of shapes) {
    const child = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      child.setAttribute(k, String(v));
    }
    svg.appendChild(child);
  }
  return svg;
}

export function createFlockBrandMarkSvg(opts = {}) {
  if (typeof document === "undefined" || typeof document.createElementNS !== "function") {
    return null;
  }
  const size = Number.isFinite(Number(opts.size)) ? Number(opts.size) : 28;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 28 28");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  if (opts.ariaLabel) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", String(opts.ariaLabel));
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  svg.setAttribute(
    "class",
    opts.className ? `flock-svg-icon ${String(opts.className)}` : "flock-svg-icon"
  );

  const tile = document.createElementNS(SVG_NS, "rect");
  tile.setAttribute("x", "0");
  tile.setAttribute("y", "0");
  tile.setAttribute("width", "28");
  tile.setAttribute("height", "28");
  tile.setAttribute("rx", "7");
  tile.setAttribute("fill", "var(--accent)");
  svg.appendChild(tile);

  const birds = [
    { d: "M16.2 8.6 Q18.1 7.0 20.0 9.6 Q21.6 7.4 23.8 7.5", strokeWidth: "2.1", opacity: "1.0" },
    { d: "M10.4 12.6 Q12.1 11.2 13.8 13.5 Q15.3 11.6 17.2 11.7", strokeWidth: "1.85", opacity: "0.84" },
    { d: "M14.2 16.7 Q15.7 15.5 17.2 17.5 Q18.5 15.9 20.2 16.0", strokeWidth: "1.65", opacity: "0.62" },
    { d: "M5.6 18.8 Q7.0 17.7 8.4 19.5 Q9.6 18.0 11.2 18.1", strokeWidth: "1.5", opacity: "0.42" }
  ];
  for (const b of birds) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", b.d);
    p.setAttribute("stroke", "#ffffff");
    p.setAttribute("stroke-width", b.strokeWidth);
    p.setAttribute("stroke-linecap", "round");
    p.setAttribute("stroke-linejoin", "round");
    p.setAttribute("stroke-opacity", b.opacity);
    svg.appendChild(p);
  }
  return svg;
}

export function iconSpanHtml(name, opts = {}) {
  const safeName = Object.prototype.hasOwnProperty.call(SVG_ICON_PATHS, name) ? name : "box";
  const size = Number.isFinite(Number(opts.size)) ? Number(opts.size) : 14;
  const cls = opts.className ? `flock-ico ${String(opts.className).replace(/[^a-zA-Z0-9_-]/g, "")}` : "flock-ico";
  return `<span class="${cls}" data-ico="${safeName}" data-ico-size="${size}"></span>`;
}

export function hydrateSvgIcons(rootEl) {
  if (!rootEl || typeof rootEl.querySelectorAll !== "function" || typeof document === "undefined") {
    return 0;
  }
  let count = 0;
  const nodes = rootEl.querySelectorAll("[data-ico]");
  for (const el of nodes) {
    if (!el || typeof el.getAttribute !== "function" || typeof el.replaceChildren !== "function") {
      continue;
    }
    const name = el.getAttribute("data-ico") || "box";
    const size = Number.parseInt(el.getAttribute("data-ico-size") || "15", 10) || 15;
    const svg = createSvgIcon(name, { size });
    if (svg) {
      el.replaceChildren(svg);
      if (typeof el.removeAttribute === "function") el.removeAttribute("data-ico");
      count += 1;
    }
  }
  return count;
}
