
import streamlit as st
import pandas as pd
import re
import unicodedata
from io import BytesIO, StringIO

st.set_page_config(page_title="公報番号 変換ツール", layout="wide")
st.title("公報番号 変換ツール")
st.markdown("""
DPS / Shareresearch の一覧ファイルと JP-NET 番号ファイル（`.DNO`, `.JNV`, `.AN`, `.TXT`、CSV / Excel）を読み込み、
**DPS / JP-NET 形式**へ変換します。

- 必要項目
    - DPS: `公報番号` または `Publication Number` を含む CSV / Excel
    - JP-NET: 1行1件の番号ファイル（`.DNO`, `.JNV`, `.AN`, `.TXT`）またはCSV / Excel（1列に A H08-000001 のように記載するか、種別と番号を別々の列にしてください。）
    - Shareresearch: `公報番号(抄録リンク)` と `公報種別` を含む CSV / Excel
- 番号貼り付け: DPS公報番号または JP-NET番号（例: `Y  H01-000001`）を1行に1件ずつ貼り付けて変換できます。

""")
st.warning("DPS番号はエキスパート検索ではなく、公報番号検索で利用してください（公報番号検索では `B2` で `B1` もヒットします）。")

input_mode = st.segmented_control("入力方法", ["ファイル", "番号貼り付け"], default="ファイル") or "ファイル"
uploaded = None
pasted_lines: list[str] = []
if input_mode == "ファイル":
    uploaded = st.file_uploader("ファイルをアップロード", type=["csv", "xlsx", "xls", "dno", "jnv", "an", "txt"])
else:
    pasted_text = st.text_area(
        "番号（1行に1件）",
        placeholder="JP64000001Y2\nJP1012441B2\n\nまたは\n\nY  H01-000001\nB  H01-012441",
        height=200,
    )
    pasted_lines = [line.strip() for line in pasted_text.splitlines() if line.strip()]

JP_NET_EXTENSIONS = {"dno", "jnv", "an", "txt"}
JP_NET_TABULAR_EXTENSIONS = {"csv", "xlsx", "xls"}
TABULAR_EXTENSIONS = {"csv", "xlsx", "xls"}
SHARERESEARCH_REQUIRED_COLUMNS = ["公報番号(抄録リンク)", "公報種別"]
DI_PUBLICATION_COLUMNS = ["公報番号", "Publication Number"]
KIND_COLUMNS = ["公報種別", "Kind Code"]

SHARERESEARCH_PREFIX_PATTERNS = [
    (r"特開平0|特表平0|特公平0|実開平0|実表平0|実公平0|特開昭|特公昭|特表昭|実開昭|実公昭|実表昭", "JP"),
    (r"特開平1|特表平1|実開平1|実表平1|実公平1", "JP1"),
    # DPSの登録番号（特許・登録実案）は7桁の番号に JP0 を付ける。
    (r"(?:特許|実登)(?=\d{7}(?!\d))", "JP0"),
    (r"特許|特表|特開|実登", "JP"),
]

# 異議決定公報はDPSでの形式が不明なため変換しない。
UNSUPPORTED_KINDS = {"C", "Z"}

JPNET_TO_DI_SUFFIX_MAP = {
    "T": "A",
    "TU": "U",
    "B": "B2",
    "B9": "B2",
    "U9": "U",
    "Y9": "Y2",
    "Y": "Y2",
}
JPNET_TO_DI_PREFIX_JP0_KINDS = {"B9", "U9", "Y9"}
JP64_H01_BOUNDARY_SERIALS = {"Y": 7600, "U": 57700, "A": 91300, "T": 500559}
REPUBLICATION_FIRST = 1979000329
REPUBLICATION_S_LAST = 2021132658
KOKOKU_SERIAL_LIMIT = 200000

DI_TO_JPNET_KIND_MAP = {
    "B*": "B9",
    "U*": "U",
    "B2": "B9",
    "B1": "B9",
    "Y2": "Y9",
    "Y*": "Y9",
    "K1": "A",
}

paren_re = re.compile(r"\(([A-Za-z])([0-9*]?)\)")
jpnet_line_re = re.compile(r"[A-Z]{1,2}[0-9]?\s+\S.*")

with st.expander("変換規則（概要）", expanded=False):
    st.markdown("""
    - JP-NET→DPS: `TU→U`, `B9→JP0...B2`, `U9→JP0...U`, `Y9→JP0...Y2`, `Y→JP...Y2`
    - DPS→JP-NET: 7/8桁の `A` は平成/昭和形式にし、連番が `5xxxxx` の場合 `T`（`K1` は `A` として変換）
    - DPS→JP-NET: `JP0` で始まる登録番号の `B/B1/B2/B*→B9`, `Y/Y2/Y*→Y9`, `U*→U`, 10桁の `A` は年次5桁目が `5` の場合 `T`
    - DPS→JP-NET: `JP03000001U` 以降の `U/U*` は `U9 3000001`
    - DPS→JP-NET: 昭和8桁の `B/B1/Y/U`、平成1〜8年（7桁・先頭1〜8）の `B/B1/Y/U` は元号形式（例: `JP63028003B2` → `B S63-028003`、`JP8001038B2` → `B H08-001038`、`JP8000001U` → `U H08-000001`）。`B/Y` で下6桁200000以上は登録番号として `B9/Y9`。昭和64年の `Y/U/TU` は `H01`、`JP64` の8桁 `A` は `A/T H01-...`
    - JP-NET→DPS: `Y H01-007600`、`U H01-057700`、`A H01-091300`、`T H01-500559` 以下は昭和64年として変換
    - 再公表: `JP2010013455A1` ⇔ `S  WO2010/013455`（1979000329〜2021132658）、それ以降は `SP WO2021/132659`
    - 異議決定公報（`C` / `Z`）は変換対象外（空欄）
    - DPS→JP-NET: `JP0` で始まる番号は先頭 `0` を削除
    - Shareresearch: 置換規則で接頭辞を正規化し、`公報種別` をサフィックス化（`特許` / `実登` の7桁番号は `JP0`）
    - Shareresearch: WO番号が8桁の場合は `WO20xxxxxxxx` に補正
    """)


def decode_text_file(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp932", "shift_jis", "utf-8"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_jpnet_lines(text: str):
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"\s+", line)
        if len(parts) < 2:
            continue
        kind = parts[0].upper()
        if not re.fullmatch(r"[A-Z]{1,2}[0-9]?", kind):
            continue
        number = "".join(parts[1:]).strip()
        rows.append({"JP-NET種別": kind, "JP-NET番号": number, "元行": raw.rstrip("\n")})
    return pd.DataFrame(rows)


def detect_pasted_format(lines: list[str]) -> str:
    jpnet_count = sum(
        bool(jpnet_line_re.fullmatch(unicodedata.normalize("NFKC", line).strip().upper()))
        for line in lines
    )
    return "JP-NET" if jpnet_count * 2 > len(lines) else "DPS"


def read_tabular_file(uploaded_file, ext: str) -> pd.DataFrame:
    data = uploaded_file.getvalue()
    if ext == "csv":
        return pd.read_csv(StringIO(decode_text_file(data)), engine="python")
    return pd.read_excel(BytesIO(data))


def read_tabular_file_with_header(uploaded_file, ext: str, header_row: int) -> pd.DataFrame:
    data = uploaded_file.getvalue()
    if ext == "csv":
        return pd.read_csv(StringIO(decode_text_file(data)), engine="python", header=header_row)
    return pd.read_excel(BytesIO(data), header=header_row)


def normalize_label(value) -> str:
    if pd.isna(value):
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def read_jpnet_tabular(uploaded_file, ext: str) -> pd.DataFrame:
    data = uploaded_file.getvalue()
    if ext == "csv":
        source_df = pd.read_csv(
            StringIO(decode_text_file(data)),
            engine="python",
            header=None,
            dtype=str,
            keep_default_na=False,
        )
    else:
        source_df = pd.read_excel(BytesIO(data), header=None, dtype=str, keep_default_na=False)

    rows = []
    for values in source_df.itertuples(index=False, name=None):
        cells = [normalize_label(value) for value in values if normalize_label(value)]
        if not cells:
            continue

        first_cell_parts = re.split(r"\s+", cells[0])
        if len(first_cell_parts) > 1:
            kind, number = first_cell_parts[0].upper(), "".join(first_cell_parts[1:])
        elif len(cells) > 1:
            kind, number = cells[0].upper(), cells[1]
        else:
            continue

        if not re.fullmatch(r"[A-Z]{1,2}[0-9]?", kind) or not re.search(r"\d", number):
            continue
        rows.append({
            "JP-NET種別": kind,
            "JP-NET番号": number,
            "元行": " ".join(cells),
        })
    return pd.DataFrame(rows, columns=["JP-NET種別", "JP-NET番号", "元行"])


def find_header_row(uploaded_file, ext: str, candidates: list[str], max_rows: int = 3) -> int | None:
    data = uploaded_file.getvalue()
    if ext == "csv":
        probe_df = pd.read_csv(StringIO(decode_text_file(data)), engine="python", header=None, nrows=max_rows)
    else:
        probe_df = pd.read_excel(BytesIO(data), header=None, nrows=max_rows)

    normalized_candidates = {normalize_label(candidate) for candidate in candidates}
    for row_index in range(min(max_rows, len(probe_df.index))):
        row_labels = {normalize_label(value) for value in probe_df.iloc[row_index].tolist()}
        if normalized_candidates.intersection(row_labels):
            return row_index
    return None


def get_publication_column(df: pd.DataFrame, candidates: list[str]) -> str | None:
    for column in candidates:
        if column in df.columns:
            return column
    return None


def get_kind_column(df: pd.DataFrame) -> str | None:
    for column in KIND_COLUMNS:
        if column in df.columns:
            return column
    return None


def has_shareresearch_columns(df: pd.DataFrame) -> bool:
    return all(column in df.columns for column in SHARERESEARCH_REQUIRED_COLUMNS)


def kind_suffix(kind: str) -> str:
    if not isinstance(kind, str):
        kind = str(kind)
    k = unicodedata.normalize("NFKC", kind).strip()
    if not k or k.lower() == "nan":
        return ""

    if k == "特許協力条約に基づいて公開された国際出願":
        return ""

    m = paren_re.search(k)
    if m:
        return m.group(1).upper() + m.group(2)

    k = k.upper().replace(" ", "")
    if re.fullmatch(r"[A-Z](?:[0-9]|\*)?", k):
        return k
    return ""


def shareresearch_to_di_value(publication_number: str, kind: str | None = None) -> str:
    if not isinstance(publication_number, str):
        publication_number = str(publication_number)

    raw = unicodedata.normalize("NFKC", publication_number).strip()
    if not raw or raw.lower() == "nan":
        return ""

    normalized = raw.upper().replace(" ", "")
    if normalized.startswith("WO"):
        normalized = normalized.replace("/", "").replace("-", "")
        if re.fullmatch(r"WO\d{8}", normalized):
            normalized = f"WO20{normalized[2:]}"
        return normalized

    suffix = kind_suffix(kind) if kind is not None else ""

    paren_match = paren_re.search(normalized)
    if paren_match:
        if not suffix:
            suffix = paren_match.group(1).upper() + paren_match.group(2)
        normalized = paren_re.sub("", normalized)

    for pat, repl in SHARERESEARCH_PREFIX_PATTERNS:
        normalized = re.sub(pat, repl, normalized)

    normalized = normalized.replace("-", "").replace("/", "")

    if not suffix:
        tail_match = re.match(r"^(JP[A-Z0-9]+?)([A-Z](?:[0-9]|\*)?)$", normalized)
        if tail_match:
            normalized = tail_match.group(1)
            suffix = tail_match.group(2)

    return normalized + suffix


def normalize_di_value(value: str) -> str:
    if not isinstance(value, str):
        value = str(value)

    normalized = unicodedata.normalize("NFKC", value).strip().upper().replace(" ", "")
    if not normalized or normalized.lower() == "nan":
        return ""

    if normalized.startswith("WO"):
        return normalized.replace("/", "").replace("-", "")

    return normalized.replace("-", "").replace("/", "")


def jpnet_pub_to_di(kind: str, number: str) -> str:
    k = str(kind).strip().upper()
    raw_n = str(number).strip().upper().replace(" ", "")
    if not raw_n or k in UNSUPPORTED_KINDS:
        return ""

    republication = re.fullmatch(r"WO(\d{4})/?(\d{5,6})", raw_n)
    if k in {"S", "SP"} and republication:
        num = republication.group(1) + republication.group(2).zfill(6)
        if int(num) >= REPUBLICATION_FIRST:
            return f"JP{num}A1"

    # WO公開番号はJP接頭辞・種別サフィックスを付けず、そのまま出力する。
    if raw_n.startswith("WO"):
        raw_n = raw_n.replace("/", "")  # "/"を削除
        return raw_n

    n = raw_n.replace("-", "").replace("/", "")

    boundary_serial = JP64_H01_BOUNDARY_SERIALS.get(k)
    era_number = re.fullmatch(r"H01(\d{6})", n)
    if boundary_serial is not None and era_number and int(era_number.group(1)) <= boundary_serial:
        n = f"64{era_number.group(1)}"

    # 例: H07-082290 -> H07082290 -> 07082290 -> 7082290
    if re.fullmatch(r"[A-Z]\d{2}\d+", n):
        n = n[1:]
        n = n.lstrip("0") or "0"

    suffix = JPNET_TO_DI_SUFFIX_MAP.get(k, k)
    prefix = "JP0" if k in JPNET_TO_DI_PREFIX_JP0_KINDS else "JP"
    return f"{prefix}{n}{suffix}"


def jpnet_an_to_di(kind: str, number: str) -> str:
    # .AN は出願番号ファイル。P=特許(A)、U=実案(U)として DI公報番号に変換する。
    k = str(kind).strip().upper()
    n = str(number).strip().replace(" ", "").replace("-", "")
    if not n:
        return ""
    suffix = "A" if k == "P" else "U" if k == "U" else k
    return f"JP{n}{suffix}"


def di_to_jpnet_pub(di: str) -> str:
    s = str(di).strip().upper().replace(" ", "")
    m = re.match(r"^JP([A-Z0-9]+?)([A-Z](?:[0-9]|\*)?)$", s)
    if not m:
        return s
    num, kind = m.group(1), m.group(2)

    if kind[0] in UNSUPPORTED_KINDS:
        return ""

    if kind == "A1" and re.fullmatch(r"\d{10}", num) and int(num) >= REPUBLICATION_FIRST:
        jpnet_kind = "S" if int(num) <= REPUBLICATION_S_LAST else "SP"
        return f"{jpnet_kind:<2} WO{num[:4]}/{num[4:]}"

    if kind in {"U", "U*"} and re.fullmatch(r"0\d{7}", num) and int(num) >= 3000001:
        return f"U9 {int(num)}"

    if kind[0] in {"B", "Y"} and re.fullmatch(r"0\d{7}", num):
        return f"{kind[0]}9 {int(num)}"

    if kind in {"B", "B1", "B2", "Y", "Y2", "U"}:
        # DPS registration numbers start with JP0, so 7-digit numbers starting 1-8 are Heisei 1-8.
        era_number = re.fullmatch(r"([1-5]\d|6[0-4]|[1-8])(\d{6})", num)
        if era_number:
            year, serial = era_number.groups()
            if kind != "U" and len(year) == 1 and int(serial) >= KOKOKU_SERIAL_LIMIT:
                return f"{'B9' if kind.startswith('B') else 'Y9'} {num}"
            if kind != "U":
                jpnet_kind = kind[0]
            elif serial.startswith("5"):
                jpnet_kind = "TU"
            else:
                jpnet_kind = "U"

            if len(year) == 1:
                era, display_year = "H", f"0{year}"
            elif year == "64" and jpnet_kind in {"Y", "U", "TU"}:
                era, display_year = "H", "01"
            else:
                era, display_year = "S", year
            return f"{jpnet_kind:<2} {era}{display_year}-{serial}"

    kind = DI_TO_JPNET_KIND_MAP.get(kind, kind)
    if kind == "A" and re.fullmatch(r"\d{7,8}", num) and int(num[:-6]) > 0:
        yy, serial = int(num[:-6]), num[-6:]
        if serial[0] == "5":
            kind = "T"
        if yy == 64:
            yy = 1
        era = "H" if yy <= 12 else "S"
        return f"{kind:<2} {era}{yy:02d}-{serial}"

    if kind == "A" and re.fullmatch(r"\d{10}", num) and num[4] == "5":
        kind = "T"

    # JP0で始まる数字の場合（B9/U9型）、先頭の0を削除する
    if num.startswith("0"):
        num = num.lstrip("0") or "0"

    # 西暦4桁+6桁なら JP-NET で YYYY-NNNNNN 形式に整形
    if re.fullmatch(r"\d{10}", num):
        num = f"{num[:4]}-{num[4:]}"
    return f"{kind:<2} {num}"


def shareresearch_to_di(df: pd.DataFrame, publication_column: str, kind_column: str | None) -> pd.DataFrame:
    if kind_column:
        di_series = df.apply(lambda row: shareresearch_to_di_value(row[publication_column], row[kind_column]), axis=1)
    else:
        di_series = df[publication_column].fillna("").map(shareresearch_to_di_value)

    result = df.copy()
    if "DPS公報番号" in result.columns:
        result.drop(columns=["DPS公報番号"], inplace=True)
    result.insert(0, "DPS公報番号", di_series)
    return result


def shareresearch_to_jpnet(df: pd.DataFrame, publication_column: str, kind_column: str | None) -> pd.DataFrame:
    di_df = shareresearch_to_di(df, publication_column, kind_column)
    result = di_df.copy()
    if "JP-NET番号" in result.columns:
        result.drop(columns=["JP-NET番号"], inplace=True)
    result.insert(0, "JP-NET番号", result["DPS公報番号"].map(di_to_jpnet_pub))
    return result


def di_table_to_di(df: pd.DataFrame, publication_column: str) -> pd.DataFrame:
    di_series = df[publication_column].fillna("").map(normalize_di_value)
    result = df.copy()
    if "DPS公報番号" in result.columns:
        result.drop(columns=["DPS公報番号"], inplace=True)
    result.insert(0, "DPS公報番号", di_series)
    return result


def di_table_to_jpnet(df: pd.DataFrame, publication_column: str) -> pd.DataFrame:
    di_df = di_table_to_di(df, publication_column)
    result = di_df.copy()
    if "JP-NET番号" in result.columns:
        result.drop(columns=["JP-NET番号"], inplace=True)
    result.insert(0, "JP-NET番号", result["DPS公報番号"].map(di_to_jpnet_pub))
    return result


def jpnet_to_output(df_jp: pd.DataFrame, conv_out: str, use_application_number: bool) -> pd.DataFrame:
    df_out = df_jp.copy()
    if conv_out == "DPS":
        if use_application_number:
            df_out.insert(0, "DPS出願番号", df_out.apply(lambda r: jpnet_an_to_di(r["JP-NET種別"], r["JP-NET番号"]), axis=1))
        else:
            df_out.insert(0, "DPS公報番号", df_out.apply(lambda r: jpnet_pub_to_di(r["JP-NET種別"], r["JP-NET番号"]), axis=1))
    return df_out


def build_dno_bytes_from_jpnet(df: pd.DataFrame) -> bytes:
    if "JP-NET番号" not in df.columns:
        return b""

    work = df.copy()
    jpnet_series = work["JP-NET番号"].fillna("").astype(str).str.strip()

    if "DPS公報番号" in work.columns:
        di_series = work["DPS公報番号"].fillna("").astype(str).str.upper()
        mask = di_series.str.contains(r"JP|WO", regex=True)
    else:
        # DPS列がない場合は JP-NET番号文字列から JP/WO を判定する。
        mask = jpnet_series.str.upper().str.contains(r"JP|WO", regex=True)

    selected = jpnet_series[mask]
    selected = selected[selected != ""]
    dno_text = "\n".join(selected.tolist())
    if dno_text:
        dno_text += "\n"
    return dno_text.encode("utf-8-sig")


def render_conversion_output(
    df_out: pd.DataFrame,
    out_name: str,
    success_message: str,
    conv_in: str,
    conv_out: str,
    show_copy_text: bool = False,
):
    st.success(success_message)
    if show_copy_text:
        if conv_out == "JP-NET":
            copy_column = "JP-NET番号" if conv_in == "DPS" else "元行"
        else:
            copy_column = "DPS出願番号" if "DPS出願番号" in df_out.columns else "DPS公報番号"
        st.subheader("変換結果（コピー用）")
        st.code("\n".join(df_out[copy_column].fillna("").astype(str)), language=None)

    st.subheader("変換結果のプレビュー（先頭50件）")
    st.dataframe(df_out.head(50))

    csv_bytes = df_out.to_csv(index=False).encode("utf-8-sig")
    st.download_button(
        label="変換済みCSVをダウンロード",
        data=csv_bytes,
        file_name=out_name,
        mime="text/csv",
    )

    if conv_out == "JP-NET":
        dno_bytes = build_dno_bytes_from_jpnet(df_out)
        st.download_button(
            label="JP/WOのみ .DNO をダウンロード",
            data=dno_bytes,
            file_name="jp_wo_only.DNO",
            mime="text/plain",
        )


in_options = ["DPS", "JP-NET"] if input_mode == "番号貼り付け" else ["DPS", "JP-NET", "Shareresearch"]
out_options = ["DPS", "JP-NET"]

if st.session_state.get("conv_in") == "DI":
    st.session_state.conv_in = "DPS"
if st.session_state.get("conv_out") == "DI":
    st.session_state.conv_out = "DPS"

if "conv_in" not in st.session_state:
    st.session_state.conv_in = "JP-NET"
if "conv_out" not in st.session_state:
    st.session_state.conv_out = "DPS"

if uploaded:
    ext = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""
    if ext in JP_NET_EXTENSIONS:
        st.session_state.conv_in = "JP-NET"
        st.session_state.conv_out = "DPS"
    elif ext in TABULAR_EXTENSIONS:
        probe_df = read_tabular_file(uploaded, ext)
        if has_shareresearch_columns(probe_df):
            st.session_state.conv_in = "Shareresearch"
        elif find_header_row(uploaded, ext, DI_PUBLICATION_COLUMNS) is not None:
            st.session_state.conv_in = "DPS"
            st.session_state.conv_out = "JP-NET"
        else:
            st.session_state.conv_in = "JP-NET"
            st.session_state.conv_out = "DPS"
elif pasted_lines:
    detected_format = detect_pasted_format(pasted_lines)
    st.session_state.conv_in = detected_format
    st.session_state.conv_out = "JP-NET" if detected_format == "DPS" else "DPS"

if st.session_state.conv_in not in in_options:
    st.session_state.conv_in = "DPS"

col1, col2 = st.columns(2)
with col1:
    conv_in = st.radio("入力形式", in_options, index=in_options.index(st.session_state.conv_in), horizontal=True)
with col2:
    conv_out = st.radio("出力形式", out_options, index=out_options.index(st.session_state.conv_out), horizontal=True)

st.session_state.conv_in = conv_in
st.session_state.conv_out = conv_out

number_type = "公報番号"
if (
    ((uploaded and ext in {"txt", *JP_NET_TABULAR_EXTENSIONS}) or pasted_lines)
    and conv_in == "JP-NET"
    and conv_out == "DPS"
):
    st.session_state.setdefault("jpnet_number_type", "公報番号")
    number_type = st.radio(
        "JP-NET番号の種類",
        ["公報番号", "出願番号"],
        horizontal=True,
        key="jpnet_number_type",
    )

current_source_sig = None
if uploaded:
    current_source_sig = (uploaded.name, len(uploaded.getvalue()))
elif pasted_lines:
    current_source_sig = ("paste", tuple(pasted_lines))

convert_button = st.button("変換", use_container_width=True, type="primary")

if pasted_lines and convert_button:
    if conv_in == "DPS":
        df = pd.DataFrame({"公報番号": pasted_lines})
        if conv_out == "DPS":
            df_out = di_table_to_di(df, "公報番号")
            out_name = "dps_numbers.csv"
            success_message = "貼り付けたDPS番号を整形しました。"
        else:
            df_out = di_table_to_jpnet(df, "公報番号")
            out_name = "jpnet_numbers.csv"
            success_message = "貼り付けたDPS番号をJP-NET公報番号へ変換しました。"
    else:
        df_jp = parse_jpnet_lines("\n".join(pasted_lines))
        if df_jp.empty:
            st.error("JP-NET番号の解析に失敗しました。`Y  H01-000001` のように種別と番号を1行に1件ずつ入力してください。")
            st.stop()

        df_out = jpnet_to_output(df_jp, conv_out, number_type == "出願番号")
        if conv_out == "JP-NET":
            st.info("JP-NET→JP-NET は入力内容をそのまま出力します。")
        out_name = "converted_jpnet.csv"
        success_message = "貼り付けたJP-NET番号を変換しました。"

    st.session_state.last_result = {
        "source_sig": current_source_sig,
        "conv_in": conv_in,
        "conv_out": conv_out,
        "df_out": df_out,
        "out_name": out_name,
        "success_message": success_message,
        "number_type": number_type,
        "show_copy_text": True,
    }
    render_conversion_output(df_out, out_name, success_message, conv_in, conv_out, show_copy_text=True)

elif uploaded and convert_button:
    ext = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""

    if conv_in in {"DPS", "Shareresearch"}:
        if ext not in TABULAR_EXTENSIONS:
            st.error(f"{conv_in}入力では CSV / Excel ファイルをアップロードしてください。")
            st.stop()

        df = read_tabular_file(uploaded, ext)
        if conv_in == "Shareresearch":
            if not has_shareresearch_columns(df):
                st.error("必要な列が不足しています: ['公報番号(抄録リンク)', '公報種別']")
                st.stop()

            publication_column = "公報番号(抄録リンク)"
            kind_column = "公報種別"
            if conv_out == "DPS":
                df_out = shareresearch_to_di(df, publication_column, kind_column)
                out_name = "dps_numbers.csv"
                success_message = "Shareresearchファイルを読み込み、DPS公報番号へ変換しました。"
            else:
                df_out = shareresearch_to_jpnet(df, publication_column, kind_column)
                out_name = "jpnet_numbers.csv"
                success_message = "Shareresearchファイルを読み込み、JP-NET公報番号へ変換しました。"
        else:
            header_row = find_header_row(uploaded, ext, DI_PUBLICATION_COLUMNS)
            if header_row is None:
                st.error("必要な列が不足しています: ['公報番号', 'Publication Number']")
                st.stop()

            df = read_tabular_file_with_header(uploaded, ext, header_row)
            publication_column = get_publication_column(df, DI_PUBLICATION_COLUMNS)

            if conv_out == "DPS":
                df_out = di_table_to_di(df, publication_column)
                out_name = "dps_numbers.csv"
                success_message = "DPSファイルを読み込み、DPS公報番号を整形しました。"
            else:
                df_out = di_table_to_jpnet(df, publication_column)
                out_name = "jpnet_numbers.csv"
                success_message = "DPSファイルを読み込み、JP-NET公報番号へ変換しました。"

        st.session_state.last_result = {
            "source_sig": current_source_sig,
            "conv_in": conv_in,
            "conv_out": conv_out,
            "df_out": df_out,
            "out_name": out_name,
            "success_message": success_message,
        }
        render_conversion_output(df_out, out_name, success_message, conv_in, conv_out)

    elif conv_in == "JP-NET":
        if ext not in JP_NET_EXTENSIONS | JP_NET_TABULAR_EXTENSIONS:
            st.error("JP-NET入力では .DNO / .JNV / .AN / .TXT、または CSV / Excel ファイルをアップロードしてください。")
            st.stop()

        if ext in JP_NET_TABULAR_EXTENSIONS:
            df_jp = read_jpnet_tabular(uploaded, ext)
        else:
            text = decode_text_file(uploaded.getvalue())
            df_jp = parse_jpnet_lines(text)
        if df_jp.empty:
            st.error("JP-NETファイルの解析に失敗しました。行形式をご確認ください。")
            st.stop()

        use_application_number = ext == "an" or (
            ext in {"txt", *JP_NET_TABULAR_EXTENSIONS} and number_type == "出願番号"
        )
        df_out = jpnet_to_output(df_jp, conv_out, use_application_number)
        if conv_out == "JP-NET":
            st.info("JP-NET→JP-NET は入力内容をそのまま出力します。")

        out_name = "converted_jpnet.csv"
        success_message = "JP-NETファイルを読み込み、変換しました。"
        st.session_state.last_result = {
            "source_sig": current_source_sig,
            "conv_in": conv_in,
            "conv_out": conv_out,
            "df_out": df_out,
            "out_name": out_name,
            "success_message": success_message,
            "number_type": number_type,
        }
        render_conversion_output(df_out, out_name, success_message, conv_in, conv_out)
else:
    cached = st.session_state.get("last_result")
    if current_source_sig and cached:
        if (
            cached.get("source_sig") == current_source_sig
            and cached.get("conv_in") == conv_in
            and cached.get("conv_out") == conv_out
            and cached.get("number_type", "公報番号") == number_type
        ):
            render_conversion_output(
                cached["df_out"],
                cached["out_name"],
                cached["success_message"],
                cached["conv_in"],
                cached["conv_out"],
                show_copy_text=cached.get("show_copy_text", False),
            )
        else:
            st.info("変換ボタンを押すと結果を表示します。")
    elif input_mode == "番号貼り付け":
        st.info("DPS公報番号または JP-NET番号を1行に1件ずつ貼り付けてください。")
    else:
        st.info("ファイル（DPS / Shareresearch の CSV / Excel、または JP-NET .DNO / .JNV / .AN / .TXT / CSV / Excel）をアップロードしてください。")
