# Fonts

Latin subsets of two variable fonts, taken from the Fontsource packages
`@fontsource-variable/inter@5.2.8` and `@fontsource-variable/jetbrains-mono@5.2.8`.
Both are under the SIL Open Font License 1.1 (see the `*-LICENSE.txt` files).

- Inter: interface text.
- JetBrains Mono: numbers, addresses and other values (`.num`).

`noto-sans-tc-5.3.1/`: Noto Sans TC for Chinese text, from
`@fontsource-variable/noto-sans-tc@5.3.1` (SIL OFL 1.1). The font is split into
108 unicode-range slices (4.5 MB in all); a browser downloads only the slices
that hold characters actually on the page. `noto-sans-tc.css` is the package's
`wght.css` with the file paths made local.

Files here are served with a one-year immutable cache (`app/main.py`). Never
replace a font in place: add it under a new file name (for example with the
package version in it) and point `style.css` at the new name.
