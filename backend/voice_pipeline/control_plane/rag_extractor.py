"""Extrator determinístico de corpus Tupi a partir do RAG (Navarro JSON, lexicon_data e vector_store.db)."""

import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Optional

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.control_plane.g2p.phoneme_inventory import tokenize_ipa
from voice_pipeline.schemas import TupiVariant, UtteranceItem

_PT_STOPWORDS: frozenset[str] = frozenset(
    {
        "de",
        "da",
        "do",
        "dos",
        "das",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "ao",
        "aos",
        "à",
        "às",
        "que",
        "com",
        "para",
        "por",
        "um",
        "uma",
        "uns",
        "umas",
        "os",
        "as",
        "como",
        "não",
        "nao",
        "são",
        "sao",
        "sobre",
        "entre",
        "este",
        "esta",
        "esse",
        "essa",
        "isso",
        "pelo",
        "pela",
        "mais",
        "muito",
        "também",
        "tambem",
        "quando",
        "onde",
        "forma",
        "língua",
        "lingua",
        "palavra",
        "palavras",
        "sílaba",
        "silaba",
        "acento",
        "verso",
        "poema",
        "dicionário",
        "dicionario",
        "universidade",
        "capítulo",
        "capitulo",
        "referências",
        "referencias",
        "página",
        "pagina",
        "edição",
        "edicao",
        "editora",
        "empréstimo",
        "emprestimo",
        "portuguesa",
        "português",
        "portugues",
        "exemplo",
        "exemplos",
        "observação",
        "apêndice",
        "análise",
        "analise",
        "traicao",
        "traição",
        "baía",
        "terra",
        "guardião",
        "guardiao",
        "antigos",
        "antigo",
        "segundo",
        "indicativo",
        "distinguem",
        "distinguem-se",
        "locativo",
        "plural",
        "indica",
        "apenas",
        "locação",
        "locacao",
        "espaço",
        "espaco",
        "tempo",
        "porém",
        "porem",
        "biblioteca",
        "digital",
        "ameríndias",
        "amerindias",
        "tupi",
        "tupí",
        "brasileiro",
        "brasileira",
        "jesuítas",
        "jesuitas",
        "gramática",
        "gramatica",
        "vocabulário",
        "vocabulario",
        "curt",
        "nimuendajú",
        "nimuendaju",
        "abbeville",
        "claude",
        "drumond",
        "carlos",
        "paraíba",
        "paraiba",
        "etnolinguistica",
        "org",
        "www",
        "http",
        "https",
        "prof",
        "alc",
        "vlb",
        "ger",
        "fig",
        "fe",
        "grande",
        "tamanho",
        "podendo",
        "pesar",
        "até",
        "ate",
        "saiu",
        "ou",
        "foi",
        "era",
        "tem",
        "ser",
        "ter",
        "sua",
        "seu",
        "seus",
        "suas",
        "ele",
        "ela",
        "eles",
        "elas",
        "aqui",
        "ali",
        "assim",
        "mesmo",
        "cada",
        "todo",
        "toda",
        "todos",
        "todas",
        "outro",
        "outra",
        "outros",
        "outras",
        "sem",
        "sob",
        "após",
        "apos",
        "antes",
        "depois",
        "durante",
        "qual",
        "quais",
        "quem",
        "cerca",
        "folha",
        "filho",
        "velho",
        "mulher",
        "homem",
        "índio",
        "indio",
        "índios",
        "indios",
        "aldeia",
        "mata",
        "água",
        "agua",
        "fogo",
    }
)

_TUPI_LEXICAL_MARKERS_RE = re.compile(
    r"(?:'|’|ỹ|ŷ|î|û|ñ|\b(?:tupã|ka'a|mba'e|yby|ybaka|katu|aba|abá|kunhã|paranã|xe|nde|yande|îandé|jurema|kanidé|apere'a|tatu|pira|taba|oka|abanga|pajé|o-ikó|o-nhe'eng)\b)",
    re.IGNORECASE,
)

_TUPI_LETTERS = "A-Za-zÀ-ÿĩũẽỹŷĨŨẼỸŶ"
_TUPI_LOWER_LETTERS = "a-zà-ÿĩũẽỹŷ"
_CLEAN_LINE_RE = re.compile(rf"^[{_TUPI_LETTERS}'’\-\s,?!.]+$")
_PT_SUFFIX_RE = re.compile(r"(?:ção|ções|mente|ismo|dade|ário|ório|tivo|tiva|ndo)$", re.IGNORECASE)
_AUTHOR_HEADER_RE = re.compile(r"^[A-ZÀ-Ý][a-zà-ÿ]+,\s+[A-ZÀ-Ý]")
_CONSONANT_CLUSTER_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]{4,}", re.IGNORECASE)

_MORPHOSYNTAX_TEMPLATES: tuple[tuple[str, str, str, TupiVariant], ...] = (
    ("Ka'a katu.", "declarativa", "morf_01", "TUPI_CLASSICO"),
    ("Mba'e pe?", "interrogativa", "morf_02", "TUPI_CLASSICO"),
    ("Ybytu katu!", "exclamativa", "morf_03", "TUPI_CLASSICO"),
    ("Îandé taba katu.", "declarativa", "morf_04", "TUPI_CLASSICO"),
    ("Xe sy katu.", "declarativa", "morf_05", "TUPI_CLASSICO"),
    ("Paranã pupé pira o-ikó.", "declarativa", "morf_06", "TUPI_CLASSICO"),
    ("Ere-îur pe, pa'i?", "interrogativa", "morf_07", "TUPI_CLASSICO"),
    ("Kunhã o-nhe'eng ka'a pupé.", "declarativa", "morf_08", "TUPI_CLASSICO"),
    ("Abanga katu o-syk.", "declarativa", "morf_09", "TUPI_CLASSICO"),
    ("So'o ka'a pupé o-ikó.", "declarativa", "morf_10", "TUPI_CLASSICO"),
    ("Ka'a puranga!", "exclamativa", "morf_11", "TUPI_REVITALIZADO"),
    ("Mba'e puranga pe?", "interrogativa", "morf_12", "TUPI_REVITALIZADO"),
    ("Ybytu puranga.", "declarativa", "morf_13", "TUPI_REVITALIZADO"),
    ("Yande taba puranga.", "declarativa", "morf_14", "TUPI_REVITALIZADO"),
    ("Yawaraté ka'a pupé o-ikó.", "declarativa", "morf_15", "TUPI_REVITALIZADO"),
    ("Guyra ybaté o-wewé.", "declarativa", "morf_16", "TUPI_REVITALIZADO"),
    ("Kuarasy o-berab!", "exclamativa", "morf_17", "TUPI_REVITALIZADO"),
    ("Yasy pituna pupé.", "declarativa", "morf_18", "TUPI_REVITALIZADO"),
    ("Paranã puranga pupé pira.", "declarativa", "morf_19", "TUPI_REVITALIZADO"),
    ("Kunhã kuñataĩ o-nhe'eng.", "declarativa", "morf_20", "TUPI_REVITALIZADO"),
)


def _infer_prosody(text: str) -> str:
    stripped = text.strip()
    if stripped.endswith("?"):
        return "interrogativa"
    if stripped.endswith("!"):
        return "exclamativa"
    return "declarativa"


def _normalize_tupi_surface(text: str) -> str:
    """Normaliza espaçamento e artefatos de pontuação (ex.: `pe?,` -> `pe,`)."""
    s = re.sub(r"\s+", " ", text).strip()
    s = re.sub(r"([?!])\s*,\s*", ", ", s)
    s = re.sub(r"\s+([,.;:?!])", r"\1", s)
    return s.strip()


def _is_clean_tupi_utterance(text: str) -> bool:
    """Filtra ruído OCR, elipses truncadas, fragmentos (< 3 letras) ou frases em português."""
    s = _normalize_tupi_surface(text)
    if len(s) < 3 or len(s) > 120:
        return False
    if "..." in s or ".." in s:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    if s.startswith("-") or s.endswith((",", "-")) or (s.isupper() and len(s) > 3):
        return False
    if not _CLEAN_LINE_RE.match(s):
        return False
    if _AUTHOR_HEADER_RE.match(s):
        return False

    alpha_only = re.sub(rf"[^{_TUPI_LOWER_LETTERS}]", "", s.lower())
    if len(alpha_only) < 3:
        return False

    words = [re.sub(rf"[^{_TUPI_LOWER_LETTERS}'’-]", "", w.lower()) for w in s.split()]
    words = [w for w in words if w]
    if not words:
        return False
    if any(w in _PT_STOPWORDS or _PT_SUFFIX_RE.search(w) or _CONSONANT_CLUSTER_RE.search(w) for w in words):
        return False
    if any(len(re.sub(rf"[^{_TUPI_LOWER_LETTERS}]", "", w)) == 1 and w not in {"a", "e", "i", "o", "u", "y"} for w in words):
        return False
    return True


def _load_reference_speaker_ids() -> tuple[str, ...]:
    """Carrega speaker IDs determinísticos de `reference_speakers/speakers_manifest.json` se existir."""
    manifest_path = Path(settings.reference_speakers_dir) / "speakers_manifest.json"
    if manifest_path.exists():
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            entries = payload.get("speakers", payload) if isinstance(payload, dict) else payload
            if isinstance(entries, list):
                ids = tuple(
                    str(entry["speaker_id"]).strip()
                    for entry in entries
                    if isinstance(entry, dict)
                    and str(entry.get("speaker_id") or "").strip().startswith("spk_")
                )
                if ids:
                    return ids
        except Exception:
            pass
    return ("spk_f_01", "spk_m_01")


def _make_utterance_id(variant: TupiVariant, source_tag: str, raw_text: str) -> str:
    prefix = "cls" if variant == "TUPI_CLASSICO" else "rev"
    digest = hashlib.sha1(f"{variant}|{raw_text.strip().lower()}".encode("utf-8")).hexdigest()[:10]
    return f"utt_{prefix}_{source_tag}_{digest}"


class TupiCorpusExtractor:
    """Extrai e normaliza enunciados Tupi em `UtteranceItem` com IPA, bridge Guaraní e IPA Kokoro."""

    def __init__(
        self,
        navarro_json_path: Optional[Path] = None,
        vector_store_path: Optional[Path] = None,
        g2p: Optional[TupiG2PCompiler] = None,
        default_speakers: Optional[dict[TupiVariant, tuple[str, ...]]] = None,
    ) -> None:
        self.navarro_json_path = Path(navarro_json_path) if navarro_json_path else settings.navarro_json_path
        self.vector_store_path = Path(vector_store_path) if vector_store_path else settings.vector_store_path
        self.g2p = g2p or TupiG2PCompiler()
        ref_speakers = _load_reference_speaker_ids()
        self.default_speakers: dict[TupiVariant, tuple[str, ...]] = default_speakers or {
            "TUPI_CLASSICO": ref_speakers,
            "TUPI_REVITALIZADO": ref_speakers,
        }

    def _pick_speaker(self, variant: TupiVariant, index: int) -> str:
        pool = self.default_speakers.get(variant) or ("spk_f_01",)
        return pool[index % len(pool)]

    def _build_item(
        self,
        raw_text: str,
        variant: TupiVariant,
        source_tag: str,
        speaker_idx: int,
        chapter_id: Optional[str] = None,
        rag_id: Optional[str] = None,
        prosody_tag: Optional[str] = None,
    ) -> Optional[UtteranceItem]:
        cleaned = _normalize_tupi_surface(raw_text)
        if not cleaned or not _is_clean_tupi_utterance(cleaned):
            return None
        ipa = self.g2p.grapheme_to_ipa(cleaned, variant)
        if not ipa or len(tokenize_ipa(ipa)) < 3:
            return None
        guarani_bridge = self.g2p.to_guarani_bridge(cleaned, variant)
        kokoro_ipa = self.g2p.to_kokoro_ipa(ipa, variant)
        return UtteranceItem(
            id=_make_utterance_id(variant, source_tag, cleaned),
            variant=variant,
            speaker_id=self._pick_speaker(variant, speaker_idx),
            raw_text=cleaned,
            ipa_phonemes=ipa,
            guarani_bridge_text=guarani_bridge,
            kokoro_ipa_text=kokoro_ipa,
            prosody_tag=prosody_tag or _infer_prosody(cleaned),
            chapter_id=chapter_id,
            rag_id=rag_id,
        )

    def extract_from_lexicon(self) -> list[UtteranceItem]:
        """Extrai lexemas e frases de exemplo de `pedagogico.lexicon_data` em modo somente leitura."""
        try:
            from pedagogico.lexicon_data import LEXICON_BY_VARIANT_CHAPTER
        except Exception:
            return []

        variant_map: dict[str, TupiVariant] = {
            "tupi_antigo": "TUPI_CLASSICO",
            "tupi_revitalizado": "TUPI_REVITALIZADO",
        }
        items: list[UtteranceItem] = []
        counter = 0

        for src_var, chapters in LEXICON_BY_VARIANT_CHAPTER.items():
            variant = variant_map.get(src_var)
            if variant is None:
                continue
            for chap_key in sorted(chapters.keys(), key=lambda k: int(k) if str(k).isdigit() else 999):
                entries: list[dict[str, Any]] = chapters[chap_key]
                for entry in entries:
                    rag_id = entry.get("rag_id")
                    for field_name in ("exemplo_uso", "palavra"):
                        candidate = str(entry.get(field_name, "")).strip()
                        if not _is_clean_tupi_utterance(candidate):
                            continue
                        utt = self._build_item(
                            raw_text=candidate,
                            variant=variant,
                            source_tag="lex",
                            speaker_idx=counter,
                            chapter_id=str(chap_key),
                            rag_id=rag_id,
                        )
                        if utt is not None:
                            items.append(utt)
                            counter += 1
        return items

    def extract_from_navarro(self, include_pending: bool = True) -> list[UtteranceItem]:
        """Extrai lemas filológicos de `candidatos_navarro.json` (sem alterar o arquivo)."""
        if not self.navarro_json_path.exists():
            return []
        try:
            payload = json.loads(self.navarro_json_path.read_text(encoding="utf-8"))
        except Exception:
            return []

        allowed_statuses = {"validado", "aguardando_revisao"} if include_pending else {"validado"}
        candidates = payload.get("candidates", [])
        items: list[UtteranceItem] = []
        counter = 0

        for cand in candidates:
            status = cand.get("status_publicacao")
            if status not in allowed_statuses:
                continue
            lema = str(cand.get("lema_original") or cand.get("lema_completo_fonte") or "").strip()
            if not _is_clean_tupi_utterance(lema):
                continue
            utt = self._build_item(
                raw_text=lema,
                variant="TUPI_CLASSICO",
                source_tag="nav",
                speaker_idx=counter,
                chapter_id="navarro_2013",
                rag_id=cand.get("id"),
            )
            if utt is not None:
                items.append(utt)
                counter += 1
        return items

    def extract_from_vector_store(self, limit: int = 80) -> list[UtteranceItem]:
        """Extrai versos e enunciados Tupi do SQLite `vector_store.db` em modo somente leitura."""
        if limit <= 0 or not self.vector_store_path.exists():
            return []

        items: list[UtteranceItem] = []
        conn: Optional[sqlite3.Connection] = None
        try:
            db_uri = f"{self.vector_store_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(db_uri, uri=True, timeout=2.0)
            rows = conn.execute(
                """
                SELECT id, document, categoria
                FROM documents
                WHERE categoria IN ('Vocabulário', 'Gramática', 'Toponímia', 'Mitologia')
                  AND length(document) BETWEEN 20 AND 1200
                ORDER BY id ASC
                LIMIT 250
                """
            ).fetchall()
        except sqlite3.Error:
            return []
        finally:
            if conn is not None:
                conn.close()

        counter = 0
        for doc_id, document, categoria in rows:
            if len(items) >= limit:
                break
            for raw_line in str(document).splitlines():
                candidate = raw_line.split(" - ", 1)[0] if " - " in raw_line else raw_line
                line = _normalize_tupi_surface(candidate)
                if not (6 <= len(line) <= 72):
                    continue
                if "lh" in line.lower() or "f" in line.lower():
                    continue
                if re.search(r"(?<!n)d|[âêô][aáeéiíoóuú]", line.lower()):
                    continue
                if not _is_clean_tupi_utterance(line):
                    continue
                if not _TUPI_LEXICAL_MARKERS_RE.search(line):
                    continue
                if " " not in line and not any(m in line.lower() for m in ("'", "’", "î", "û", "ỹ", "ŷ", "ñ")):
                    continue
                utt = self._build_item(
                    raw_text=line,
                    variant="TUPI_CLASSICO",
                    source_tag="rag",
                    speaker_idx=counter,
                    chapter_id=str(categoria or "rag"),
                    rag_id=str(doc_id),
                )
                if utt is not None:
                    items.append(utt)
                    counter += 1
                    if len(items) >= limit:
                        break
        return items

    def expand_morphosyntax(self, limit_per_variant: int = 20) -> list[UtteranceItem]:
        """Expansão morfossintática combinatória determinística para ambas as variantes."""
        items: list[UtteranceItem] = []
        counts: dict[TupiVariant, int] = {"TUPI_CLASSICO": 0, "TUPI_REVITALIZADO": 0}

        for idx, (text, prosody, tag, variant) in enumerate(_MORPHOSYNTAX_TEMPLATES):
            if counts[variant] >= limit_per_variant:
                continue
            utt = self._build_item(
                raw_text=text,
                variant=variant,
                source_tag="morf",
                speaker_idx=idx,
                chapter_id="morfossintaxe",
                rag_id=tag,
                prosody_tag=prosody,
            )
            if utt is not None:
                items.append(utt)
                counts[variant] += 1

        # Combinações produtivas sujeito + objeto/lugar + predicado para fallback robusto
        classical_subjects = ("Xe", "Nde", "Îandé", "Kunhã", "Abá")
        classical_predicates = ("ka'a pupé o-ikó", "mba'e katu o-monhang", "paranã o-epîak")
        revitalized_subjects = ("Xe", "Yande", "Kunhã", "Yawaraté", "Guyra")
        revitalized_predicates = ("ka'a pupé o-ikó", "paranã puranga o-epîak", "ybytu pupé o-wewé")

        combos: list[tuple[TupiVariant, str]] = []
        for s in classical_subjects:
            for p in classical_predicates:
                combos.append(("TUPI_CLASSICO", f"{s} {p}."))
        for s in revitalized_subjects:
            for p in revitalized_predicates:
                combos.append(("TUPI_REVITALIZADO", f"{s} {p}."))

        for idx, (variant, sentence) in enumerate(combos):
            if counts[variant] >= limit_per_variant:
                continue
            utt = self._build_item(
                raw_text=sentence,
                variant=variant,
                source_tag="comb",
                speaker_idx=idx,
                chapter_id="expansao_combinatoria",
                rag_id=f"comb_{variant.lower()}_{idx:03d}",
                prosody_tag="declarativa",
            )
            if utt is not None:
                items.append(utt)
                counts[variant] += 1

        return items

    def extract_all(
        self,
        limit: Optional[int] = None,
        variants: tuple[TupiVariant, ...] = ("TUPI_CLASSICO", "TUPI_REVITALIZADO"),
        include_vector_store: bool = True,
        include_expansion: bool = True,
    ) -> list[UtteranceItem]:
        """Extrai, deduplica e intercala sentenças completas e palavras isoladas das duas variantes."""
        lex_items = self.extract_from_lexicon()
        nav_items = self.extract_from_navarro()
        rag_items = self.extract_from_vector_store(limit=60) if include_vector_store else []
        morf_items = self.expand_morphosyntax(limit_per_variant=25) if include_expansion else []

        # Agrupa por variante e por tipo (sentenças completas vs palavras isoladas/Navarro)
        buckets: dict[TupiVariant, dict[str, list[UtteranceItem]]] = {
            v: {"sentences": [], "navarro": [], "rag": [], "words": []} for v in variants
        }
        seen: set[tuple[TupiVariant, str]] = set()

        def _push(item: UtteranceItem, slot: str) -> None:
            if item.variant not in buckets:
                return
            norm_surface = re.sub(rf"[^{_TUPI_LOWER_LETTERS}'’\s]", "", item.raw_text.lower()).strip()
            dedup_key = (item.variant, norm_surface)
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            buckets[item.variant][slot].append(item)

        for item in lex_items:
            _push(item, "sentences" if " " in item.raw_text else "words")
        for item in morf_items:
            _push(item, "sentences")
        for item in nav_items:
            _push(item, "navarro")
        for item in rag_items:
            _push(item, "rag" if " " in item.raw_text else "words")

        # Intercalação equilibrada dentro de cada variante (sentenças + Navarro + RAG + léxico)
        by_variant: dict[TupiVariant, list[UtteranceItem]] = {v: [] for v in variants}
        slot_order = ("sentences", "navarro", "sentences", "rag", "words")
        for variant in variants:
            v_buckets = buckets[variant]
            cursors = {k: 0 for k in v_buckets}
            while True:
                progressed = False
                for slot in slot_order:
                    idx = cursors[slot]
                    if idx < len(v_buckets[slot]):
                        by_variant[variant].append(v_buckets[slot][idx])
                        cursors[slot] = idx + 1
                        progressed = True
                if not progressed:
                    break

        # Intercalação determinística entre variantes com alternância equilibrada de locutores
        interleaved: list[UtteranceItem] = []
        max_len = max((len(v) for v in by_variant.values()), default=0)
        for idx in range(max_len):
            for v_offset, variant in enumerate(variants):
                bucket = by_variant[variant]
                if idx < len(bucket):
                    item = bucket[idx]
                    target_spk = self._pick_speaker(variant, idx + v_offset)
                    if item.speaker_id != target_spk:
                        item = item.model_copy(update={"speaker_id": target_spk})
                    interleaved.append(item)
                    if limit is not None and len(interleaved) >= limit:
                        return interleaved

        return interleaved

    def extract_full_sentences(
        self,
        limit: int = 120,
        speaker_id: str = "navarro",
    ) -> list[UtteranceItem]:
        """Extrai sentenças completas (>= 3 palavras) de Tupi Antigo clássico para síntese com locutor alvo."""
        if limit <= 0:
            return []

        nav_items = self.extract_from_navarro()
        rag_items = self.extract_from_vector_store(limit=max(120, limit * 2))
        morf_items = self.expand_morphosyntax(limit_per_variant=max(60, limit))
        lex_items = self.extract_from_lexicon()

        seen: set[str] = set()
        results: list[UtteranceItem] = []

        for item in (*nav_items, *rag_items, *morf_items, *lex_items):
            if item.variant != "TUPI_CLASSICO":
                continue
            words = [w for w in item.raw_text.strip().split() if w]
            if len(words) < 3:
                continue
            norm_surface = re.sub(rf"[^{_TUPI_LOWER_LETTERS}'’\s]", "", item.raw_text.lower()).strip()
            if not norm_surface or norm_surface in seen:
                continue
            seen.add(norm_surface)
            results.append(item.model_copy(update={"speaker_id": speaker_id}))
            if len(results) >= limit:
                break

        return results

        return interleaved

    def extract_full_sentences(
        self,
        limit: int = 120,
        speaker_id: str = "navarro",
    ) -> list[UtteranceItem]:
        """Extrai sentenças completas (>= 3 palavras) de Tupi Antigo clássico para síntese com locutor alvo."""
        if limit <= 0:
            return []

        nav_items = self.extract_from_navarro()
        rag_items = self.extract_from_vector_store(limit=max(120, limit * 2))
        morf_items = self.expand_morphosyntax(limit_per_variant=max(60, limit))
        lex_items = self.extract_from_lexicon()

        seen: set[str] = set()
        results: list[UtteranceItem] = []

        for item in (*nav_items, *rag_items, *morf_items, *lex_items):
            if item.variant != "TUPI_CLASSICO":
                continue
            words = [w for w in item.raw_text.strip().split() if w]
            if len(words) < 3:
                continue
            norm_surface = re.sub(rf"[^{_TUPI_LOWER_LETTERS}'’\s]", "", item.raw_text.lower()).strip()
            if not norm_surface or norm_surface in seen:
                continue
            seen.add(norm_surface)
            results.append(item.model_copy(update={"speaker_id": speaker_id}))
            if len(results) >= limit:
                break

        return results
