# Bundled fonts

The interface uses Source Serif 4 for Latin headings, Noto Serif SC for Chinese headings and reading, and Noto Sans SC for controls and interface text. These are open-source alternatives used for this design, not Claude's proprietary fonts.

The WOFF2 subsets and CSS were retrieved from the Google Fonts CSS API on 2026-10-06. Fonts are served by this application; visitors make no Google Fonts requests. Unicode ranges allow browsers to load only the subsets needed by the page. Original SIL Open Font License files are included here.

Sources: https://github.com/google/fonts/tree/main/ofl/sourceserif4, https://github.com/google/fonts/tree/main/ofl/notoserifsc, https://github.com/google/fonts/tree/main/ofl/notosanssc.

Font URLs include the first 12 hexadecimal digits of their SHA-256 content hash,
so browsers can safely reuse them without repeated downloads for each weight.
After replacing a font or regenerating this stylesheet, run
`python tools/version_font_assets.py` and commit the refreshed `fonts.css`.
`python tools/version_font_assets.py --check` validates the versions without editing.
