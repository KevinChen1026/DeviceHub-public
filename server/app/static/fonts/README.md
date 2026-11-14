# Fonts

Latin subsets of two variable fonts, taken from the Fontsource packages
`@fontsource-variable/inter@5.2.8` and `@fontsource-variable/jetbrains-mono@5.2.8`.
Both are under the SIL Open Font License 1.1 (see the `*-LICENSE.txt` files).

- Inter: interface text.
- JetBrains Mono: numbers, addresses and other values (`.num`).

Chinese text uses the system font (Microsoft JhengHei, PingFang TC, Noto Sans TC):
a CJK web font would add several megabytes.

Files here are served with a one-year immutable cache (`app/main.py`). Never
replace a font in place: add it under a new file name (for example with the
package version in it) and point `style.css` at the new name.
