# Reading scans on this computer, 22 December 2026

One run each on six generated pages (one 11-line Times page with a small
table, altered six ways), copied by the agent from terminal output. Not real
scans; one font, English only. Other programs were running and about 2 GB of
memory was free, so the times are rough.

"Characters" is 1 minus the normalized edit distance to the true text, spaces
ignored, so wrong reading order also counts against it.

| Page | Windows | PP-OCRv4 (rapidocr-onnxruntime 1.4.4) | PP-OCRv6 small (rapidocr 3.10.1) |
|---|---|---|---|
| Clean | 0.890, 1.0 s | 0.908, 20.8 s | 1.000, 8.0 s |
| Skewed 3 degrees | 0.897, 1.0 s | 0.848, 15.7 s | 0.960, 6.8 s |
| Fax, 75 dpi | 0.897, 0.8 s | 0.998, 15.3 s | 1.000, 5.8 s |
| Noise and blur | 0.188, 1.4 s | 0.714, 15.1 s | 0.973, 6.5 s |
| Dim photo | 0.899, 1.3 s | 0.996, 17.9 s | 1.000, 6.3 s |
| Sideways | 0.009, 0.9 s | 0.253, 18.6 s | 0.582, 6.9 s |

PP-OCRv4 ran with default threads, PP-OCRv6 with four, so their times are not
a like-for-like comparison. Both PP-OCR columns used a row-joining step in the
test script; the shipped one also separates two columns.

A dense 30-line A4 page took 13.3 to 17.5 s with four threads, 19.3 to 25.3 s
with eight and 26.8 to 28.1 s with the default.

On the noisy page PP-OCRv6 still misread some characters ("20%" as "202≈",
"1,526.45" as "1.526.45"): numbers must be checked against the paper.

Not tested: handwriting, other languages, real phone photos. A sideways page
with no rotation recorded in the file is read poorly by all three.
