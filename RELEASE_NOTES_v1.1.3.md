# Messiahs v1.1.3 發布說明

## 內容

附則補方程式的小版本。憲法條文與閘門行為都沒有改。

## 新增

- 附則（APPENDIX-6BIT.md）新增一節，只加方程式：
  - 中間位重組：由 V 的各位 y1..y6，組成新的六位元值，低三位依序為 y2、y3、y4，高三位依序為 y3、y4、y5：V_in = y2·2⁰ + y3·2¹ + y4·2² + y3·2³ + y4·2⁴ + y5·2⁵。例：63 → 63、0 → 0、15 → 31、42 → 21。
  - 距離的另一種寫法：d(A,B) = popcount(A ⊕ B)，與既有的 d(A,B) = Σ|aᵢ−bᵢ| 相等。
  - 只作顯示與反思，不改權限；權限依第十九條。
- 原有附則文字（含由來）未刪改。
- `gate/appendix6.py` 新增 `inner(v)` 與 `distance_popcount(a, b)`，並在 `demo/appendix-test.py` 補上手算值測試。燈號顯示未改。
- 修正：`distance_popcount(a, b)` 原本使用 Python 3.10 才有的 `int.bit_count()`，與本專案標明的 Python 3.9+ 不符；改用與既有 `distance()` 相同的 `bin(x).count("1")`，Python 3.9 也能執行。

## 測試狀態與限制

- 只由開發方在本機與 GitHub CI（Ubuntu）自行測試，未經獨立檢驗。
- v1.1.0 發布說明列出的其他限制仍然適用。

## 授權

- 程式：PolyForm Noncommercial 1.0.0
- 憲法文字：CC BY-NC 4.0
