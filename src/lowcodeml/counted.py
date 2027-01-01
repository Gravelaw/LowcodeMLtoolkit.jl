"""Who is behind the rows of a table. Numbers about fewer than a handful of people do not go to an AI assistant, so the
people have to be counted, also in a table that was made from others.

Most ways to make a table keep the column that says who a row is about. SQL does not have to: it can repeat one row
until it looks like many. "Combine tables" can leave it out as well. Such a table is `unsure`, whoever made it, and so
is every table made from it, until a person allows its numbers.
"""

from __future__ import annotations

import contextlib
import contextvars
import itertools
import json
import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

import polars as pl

from . import by_place as by_place_
from . import data, reading, typed
from . import portable as core
from .portable import NUMERIC_TYPES, ROW, PipelineError, names_after
from .project import ACTOR, Store
from .words import listed

WHO = ("id", "group")  # roles of columns that say who a row is about
FEW = 5


def behind(meta: dict) -> list[str]:
    """The names of the tables that a table was made from."""
    source = meta["source"]
    one = [(source.get(k) or {}).get("table") for k in ("copied", "of_run")]
    return [*dict.fromkeys([*(source.get("inputs") or {}), *filter(None, one)])]


def _links(recipe: dict) -> Iterable[tuple[list[str], list]]:
    """The tables that were matched to the first one, each with the pairs of columns they were matched on."""
    for link in recipe.get("links") or [recipe]:
        yield link.get("tables") or [link.get("table")], link.get("on") or []


PERSON, THING = "person", "thing"
ALLOW = "A person can allow it in the project settings."

# Words for people. A column called one of these, or one of these with "id", "no" or "code" behind it, names people.
_PEOPLE = (
    "patient|u?subj|subject|person|participant|player|customer|client|user|member|student|pupil|employee|staff|worker|"
    "athlete|respondent|child|donor|animal|mouse|doctor|physician|nurse|teacher|driver|passenger|owner|tenant|resident|"
    "citizen|beneficiary|insured|voter|applicant|candidate|borrower|guest|visitor|subscriber|(?:full|last|sur)[ _]?name"
)
_BY_WORD = re.compile(rf"^(?:(?:.*[^a-z])?(?:{_PEOPLE})s?|names?)$", re.I)  # `name` alone, but not city_name
_BY_CODE = re.compile(
    rf"^(?:.*[^a-z])?(?:(?:{_PEOPLE}|account|household|family|case|person(?:al|nel)|insurance|passport)s?[ _.-]*"
    r"(?:id|no|nr|num|number|code|key|#)|mrn|nhs|ssn|pid|usubjid|subjid)$",
    re.I,
)
# Numbers of kinds, such as category_id. Several rows share one because they are alike.
_OF_KINDS = re.compile(
    r"(?:^|[^a-z])(?:type|kind|group|class|segment|tier|level|cluster|category|grade|status|state|country|region|city|"
    r"language|currency|gender|sex|arm|cohort|label|reason)[ _.-]*id$",
    re.I,
)
# Amounts, such as number_of_patients, n_customers, patient_count and days_since_staff. A count is not a person.
_AMOUNTS = re.compile(
    r"(?:^|[^a-z])(?:number|count|total|share|percent|rate|amount|sum|average|mean|seconds?|minutes?|hours?|days?|weeks?|"
    r"months?|years?|time)s?[ _.-]+(?:of|since|per|before|after|until|between|with|from)(?:[^a-z]|$)"
    r"|^(?:n|nr|num|no|count|total|avg|average|mean|sum|share|percent)[ _.-].*s$|[^a-z](?:count|total|share|rate|percent)$",
    re.I,
)
# The same in other languages, as `_plain` writes a name: small letters without accents, in separate words. German and
# Dutch write a number and whose it is in one word, such as Kundennummer. A word that is not here is no gap: then a
# person is asked, see `unsaid`.
_ELSEWHERE = "|".join(
    (
        # German
        "patient(?:in|en|innen)?|kund|kunden?|kundin|klient(?:in|en)?|mitarbeiter(?:in|innen)?|mitarbeitende[rn]?|"
        "beschaftigte[rn]?|angestellte[rn]?|arbeitnehmer(?:in)?|personal|person(?:en)?|mitglied(?:er)?|"
        "teilnehmer(?:in)?|teilnehmende[rn]?|proband(?:in|en)?|versicherte[rn]?|versicherten|schuler(?:in)?|"
        "schueler(?:in)?|studierende[rn]?|student(?:in|en)|arzt|arztin|aerztin|pfleger(?:in)?|lehrer(?:in)?|"
        "fahrer(?:in)?|nutzer(?:in)?|benutzer(?:in)?|bewohner(?:in)?|einwohner|mieter(?:in)?|spieler(?:in)?|"
        "verkaufer(?:in)?|verkaeufer(?:in)?|bearbeiter(?:in)?|sachbearbeiter(?:in)?|vertreter(?:in)?|kind(?:er)?|"
        "burger|buerger|spender(?:in)?|besitzer(?:in)?|inhaber(?:in)?|(?:vor|nach|zu|familien)name[n]?",
        # Dutch
        "patienten|klant(?:en)?|clienten|medewerkers?|medewerkster|werknemers?|personeel|personeels|leden|lid|"
        "deelnemers?|leerling(?:en)?|arts|artsen|huisarts|verpleegkundige|docent(?:en)?|chauffeurs?|gebruikers?|"
        "bewoners?|huurders?|spelers?|verkopers?|verzekerden?|eigenaar|naam|(?:voor|achter)naam",
        # French
        "patiente?s?|clients?|cliente|employee?s?|salariee?s?|collaborat(?:eur|rice)s?|personnes?|membres?|adherente?s?|"
        "participante?s?|sujets?|assuree?s?|eleves?|etudiante?s?|medecins?|infirmi(?:er|ere)s?|enseignante?s?|"
        "conducteurs?|utilisat(?:eur|rice)s?|vendeurs?|vendeuses?|locataires?|joueurs?|enfants?|beneficiaires?|noms?|"
        "prenoms?|agents?",
        # Spanish, Portuguese, Italian
        "pacientes?|clientes?|empleados?|empleadas?|trabajador(?:a|es)?|personas?|miembros?|participantes?|sujetos?|"
        "asegurados?|alumnos?|alumnas?|estudiantes?|medicos?|medicas?|enfermer[oa]s?|conductor(?:es)?|usuarios?|"
        "vendedor(?:a|es)?|jugador(?:es)?|ninos?|apellidos?|nombres?|funcionarios?|empregados?|colaborador(?:a|es)?|"
        "pessoas?|membros?|alunos?|estudantes?|nomes?|sobrenomes?|pazient[ei]|client[ei]|dipendent[ei]|lavorator[ei]|"
        "person[ae]|membr[oi]|partecipant[ei]|soggett[oi]|assicurat[oi]|student[ei]|medic[oi]|utent[ei]|cognom[ei]",
        # Danish, Norwegian, Swedish, Finnish, Polish, Czech, Turkish, Indonesian
        "pasient(?:er)?|kunder?|medarbejdere?|medarbeidere?|medarbetare|ansatte?|anstalld[ae]?|deltager[e]?|deltakere?|"
        "deltagare|elever?|laege|lege|lakare|brugere?|brukere?|anvandare|(?:for|efter|etter)?namn|"
        "(?:for|efter|etter)?navn|potilas|asiakas|tyontekija|henkilo|nimi|sukunimi|pacjent(?:ka)?|klient(?:ka)?|"
        "pracowni(?:k|ca)|osoba|uczen|lekarz|imie|nazwisko|zakaznik|zamestnanec|jmeno|prijmeni|hasta|musteri|calisan|"
        "kisi|ogrenci|doktor|isim|soyad|soyisim|pasien|pelanggan|karyawan|nama",
        # other scripts
        "患者|患者名|氏名|名前|姓名|客户|顾客|員工|员工|职工|学生|社員|従業員|顧客|会員|환자|이름|성명|고객|직원|학생|"
        "пациент|клиент|сотрудник|работник|фамилия|имя|фио|участник|студент|ученик|врач|πελατης|ασθενης|ονομα|"
        "करमचर|मरज|गरहक|छतर|शकषक|नम|"
        "المريض|مريض|العميل|عميل|الموظف|موظف|الاسم|اسم|מטופל|לקוח|עובד|שם",
    )
)
_NUMBER_OF = (
    r"(?:id|nr|no|num|nummer|nummern|numero|number|code|kode|codigo|codice|cod|key|kennung|kennzeichen|kennzahl|"
    r"schlussel|schluessel|numer|cislo|numarasi|номер|код|番号|编号|編號|id番号|번호)"
)
_BY_WORD_ELSEWHERE = re.compile(rf"^(?:.*[^\w])?(?:{_ELSEWHERE})$")
_BY_CODE_ELSEWHERE = re.compile(
    rf"^(?:.*[^\w])?(?:{_ELSEWHERE}|matrikel|versicherungs|versicherten|sozialversicherungs|rentenversicherungs|konto|"
    rf"steuer|haushalts?|fall|dossier|securite sociale|rekening|polis)s?[ .-]*{_NUMBER_OF}$"
    rf"|^(?:.*[^\w])?{_NUMBER_OF}[ .]*(?:(?:de|del|du|di|do|da|des|d)[ .]*(?:la[ .]*|l[ .]*)?)?(?:{_ELSEWHERE})$"
    r"|^(?:bsn|matricule|matricola|legajo|nir|nss|ipp|dni|nif|nie|cpf|rut|curp|pesel|cpr|personnummer|personnr|"
    r"fodselsnummer|codice fiscale|numero de securite sociale|svnr|ahv|身份证|身份证号|снилс|инн)$"
)
_AMOUNTS_ELSEWHERE = re.compile(
    r"^(?:anzahl|zahl|summe|anteil|aantal|som|nombre|nb|nbr|somme|cantidad|suma|quantidade|quantita|antal|antall|liczba|"
    r"pocet|sayi|jumlah) "
)
# Words for things. A column called so is no question: its codes and names are those of shops, machines or places.
_THINGS = re.compile(
    r"(?:^|[^\w])(?:shop|store|branch|outlet|warehouse|product|item|article|sku|brand|model|make|machine|device|sensor|"
    r"engine|station|site|plant|city|town|village|country|nation|region|state|province|district|county|area|zone|"
    r"neighbou?rhood|location|place|airport|airline|flight|route|port|ship|vessel|vehicle|car|truck|category|type|kind|"
    r"class|group|segment|tier|level|grade|status|stage|phase|channel|currency|unit|year|quarter|month|week|day|date|"
    r"time|season|period|weather|department|dept|ward|room|team|division|industry|sector|school|college|university|"
    r"hospital|clinic|company|supplier|vendor|manufacturer|language|colou?r|size|version|source|reason|method|material|"
    r"species|breed|variety|genre|title|song|movie|book|game|opening|event|campaign|page|url|file|batch|lot|order|"
    r"invoice|receipt|ticket|transaction|parcel|house|building|planet|star|gene|drug|test|treatment|arm|visit|"
    r"diagnosis|disease|symptom|cabin)s?$"
)
_FEW_NAMES, _FEW_NUMBERS = 5, 10  # fewer different ones in a column without "id" are kinds, not people


def _plain(name: str) -> str:
    """The name of a column in small letters without accents, and in separate words: PatientenNr as `patienten nr`."""
    name = re.sub(r"(?<=[^\W\d_A-Z])(?=[A-Z])", " ", name).lower().translate(_LETTERS)
    name = "".join(c for c in unicodedata.normalize("NFKD", name) if unicodedata.category(c)[0] != "M")
    return re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", name)).strip()


_LETTERS = str.maketrans({"ß": "ss", "ø": "o", "ł": "l", "æ": "ae", "œ": "oe", "đ": "d", "ı": "i"})


# The whole name of a column, because in many languages the first word says what it is.
_THINGS_IN_WORDS = (
    # German, Dutch
    "Abteilung Station Stadt Ort Land Bundesland Region Klinik Krankenhaus Filiale Produkt Artikel Marke Kategorie "
    "Art Typ Gruppe Geschlecht Farbe Größe Grund Diagnose Behandlung Maschine Gerät Standort Straße Branche "
    "Afdeling Stad Plaats Provincie Regio Ziekenhuis Winkel Merk Categorie Soort Groep Geslacht Kleur Reden "
    # French, Spanish, Portuguese, Italian
    "service département ville pays région hôpital clinique magasin produit marque catégorie sexe couleur motif "
    "departamento servicio ciudad país región provincia hospital clínica tienda producto marca categoría tipo grupo "
    "sexo motivo diagnóstico serviço cidade região estado loja produto categoria reparto dipartimento città paese "
    "regione ospedale clinica negozio prodotto gruppo sesso colore diagnosi "
    # Danish, Norwegian, Swedish, Finnish, Polish, Czech, Turkish, Indonesian
    "afdeling avdeling avdelning sygehus sykehus sjukhus butik butikk kategori produkt osasto kaupunki maa sairaala "
    "oddział dział miasto kraj szpital sklep kategoria oddělení město země nemocnice bölüm şehir ülke hastane ürün "
    "departemen kota negara "
    # Chinese, Japanese, Korean
    "部门 部門 科室 科別 病区 病房 医院 醫院 城市 省份 地区 地區 国家 國家 门店 商店 产品 產品 商品 品牌 类别 類別 类型 種類 性别 "
    "性別 诊断 原因 部署 課 診療科 科 病棟 病院 都市 市区町村 都道府県 県 国 地域 店舗 支店 製品 カテゴリ カテゴリー 診断 色 "
    "부서 진료과 과 병동 병원 도시 지역 국가 매장 지점 제품 상품 종류 성별 진단 "
    # Russian, Arabic, Hebrew, Hindi
    "отдел отделение город страна регион область больница клиника магазин продукт товар категория тип группа пол "
    "диагноз причина القسم قسم الإدارة الجناح جناح المستشفى مستشفى المدينة مدينة البلد الدولة المنطقة المتجر المنتج "
    "الفئة النوع الجنس التشخيص מחלקה עיר מדינה אזור חנות מוצר विभाग शहर देश राज्य अस्पताल"
)
_THINGS_ELSEWHERE = {_plain(word) for word in _THINGS_IN_WORDS.split()}
# "Name of the department", in languages that write it in one word with the thing, or before it.
_NAME_ELSEWHERE = re.compile(r"(?<=.)(?:名称|名稱|名|代码|代碼|コード|명)$|^(?:اسم|رمز) ")


def _is_code(name: str) -> bool:
    """Whether a column called this holds codes of people."""
    return bool(_BY_CODE.search(name) or _BY_CODE_ELSEWHERE.search(_plain(name)))


def _is_amount(name: str) -> bool:
    return bool(_AMOUNTS.search(name) or _AMOUNTS_ELSEWHERE.search(_plain(name)))


def _is_thing(name: str) -> bool:
    """Whether a column is called after a kind of thing. The last word says it: a ticket_holder is no ticket. With "of"
    the first one does: a head of department is a person."""
    name = _plain(name)
    if re.sub(_NAME_ELSEWHERE, "", name) in _THINGS_ELSEWHERE:
        return True
    name = re.sub(rf"^(?:name|{_NUMBER_OF}) of (?:the )?", "", name)
    name = name.partition(" of ")[0]
    return bool(_THINGS.search(re.sub(rf"(?: (?:name|{_NUMBER_OF}))+$", "", name)))


def _is_word(name: str) -> bool:
    """Whether a column called this names people."""
    return bool(_BY_WORD.search(name) or _BY_WORD_ELSEWHERE.search(_plain(name)))


def stands_for(store: Store, table: str, seen: frozenset[str] = frozenset()) -> dict[str, str]:
    """What a person answered about the columns of this table: each value is a person, or a thing such as a shop.

    An answer belongs to a column of one table. It follows the column under a new name, into a copy and through a join.
    It does not go to another table by the name of a column, because that can hold other values."""
    tables = store.manifest()["tables"]
    if table in seen or table not in tables:
        return {}
    meta, now, seen = data.table_meta(store, table), data.names_now(store, table), seen | {table}
    source, found = meta["source"], {}
    before = {t: stands_for(store, t, seen) for t in behind(meta) if t != table}
    if copied := (source.get("copied") or {}).get("table"):
        found = {now.get(c, c): a for c, a in before.get(copied, {}).items() if c in meta["types"]}
    for column, made in (source.get("made") or {}).items():
        answers = {before.get(t, {}).get(c) for t, c in made["from"]} if not made["how"] else set()
        if PERSON in answers or answers == {THING}:
            found[now.get(column, column)] = PERSON if PERSON in answers else THING
    return found | tables[table].get("stands_for", {})


def who(store: Store, table: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """The columns that say who a row is about: those with such a use here, in any other table under the same name, or
    in a table that this one was made from. Not those of which a person said that they stand for things."""
    tables = store.manifest()["tables"]
    types, now = data.table_types(store, table), data.names_now(store, table)
    found = {c for t in tables.values() for c, r in t["roles"].items() if r in WHO and c in types}
    answers = stands_for(store, table)
    found |= {c for c, a in answers.items() if a == PERSON}
    if table in seen:
        return found - {c for c, a in answers.items() if a == THING}
    meta, seen = data.table_meta(store, table), seen | {table}
    before = {t: who(store, t, seen) for t in behind(meta) if t in tables and t != table}
    for old in set().union(*before.values()):
        found.add(now.get(old, old))
    for column, made in (meta["source"].get("made") or {}).items():
        if not made["how"] and any(c in before.get(t, ()) for t, c in made["from"]):
            found.add(now.get(column, column))
    for matched, on in _links(meta["options"].get("combine") or {}):
        ids = set().union(*(before.get(t, set()) for t in matched if t))
        found |= {now.get(a, a) for a, b in on if b in ids}
    return found & set(types) - {c for c, a in answers.items() if a == THING}


def guessed(
    store: Store, table: str, seen: frozenset[str] = frozenset(), from_the_first: bool = False
) -> set[str]:
    """Columns that look like they say who or what a row is about, where nobody said so. An answer or a use settles it.

    The name that a column had in the file counts too, and so does what its values are called in the table they come
    from: a new name makes nobody disappear.

    A column `patient` with three names can be three patients or three kinds of them. `from_the_first` takes them for
    patients."""
    found, others = _guess(store, table, seen, from_the_first)
    # A visit_id counts nobody where a patient_id does.
    return found or (set() if who(store, table) else others)


def _guess(
    store: Store, table: str, seen: frozenset[str], from_the_first: bool, alone: bool = False
) -> tuple[set[str], set[str]]:
    """The columns that seem to name people, and those that only tell rows apart, such as visit_id. With `alone`, also
    a column in which each is there once: such a list of people gives an average of the one who is alone in a ward."""
    tables = store.manifest()["tables"]
    lf, _ = data.scoped_scan(store, table)
    schema, now = lf.collect_schema(), data.names_now(store, table)
    said = who(store, table)
    settled = {*stands_for(store, table), *said, ROW}
    meta, seen = data.table_meta(store, table), seen | {table}
    before = {
        t: _guess(store, t, seen, from_the_first, alone)[0] or guessed(store, t, seen, from_the_first)
        for t in behind(meta)
        if t in tables and t not in seen
    }
    copied = before.get((meta["source"].get("copied") or {}).get("table"), set())
    comes = {now.get(c, c) for c in meta["types"] if c in copied}
    for column, made in (meta["source"].get("made") or {}).items():
        if not made["how"] and any(c in before.get(t, ()) for t, c in made["from"]):
            comes.add(now.get(column, column))
    called = {c: {c} for c in schema if c not in settled and not isinstance(schema[c], pl.List | pl.Struct)}
    for old, name in now.items():
        if name in called:
            called[name].add(old)

    def like(column: str, wanted: Callable[[str], Any]) -> bool:
        return any(wanted(name) for name in called[column])

    names = [
        c
        for c in called
        if c in comes
        or (
            (like(c, _is_code) or like(c, _is_word) or like(c, data.names_rows))
            and not like(c, _OF_KINDS.search)
            and not (schema[c].is_numeric() and all(map(_is_amount, called[c])))
        )
    ]
    if not names:
        return set(), set()
    numbers = [c for c in names if schema[c].is_numeric()]
    counts = lf.select(
        *((pl.col(c) <= 0).any().alias(f"{i} none") for i, c in enumerate(names) if c in numbers),
        *(pl.col(c).count().alias(f"{i}") for i, c in enumerate(names)),
        *(pl.col(c).drop_nulls().n_unique().alias(f"{i} different") for i, c in enumerate(names)),
    )
    counts = counts.collect(engine="streaming").row(0, named=True)
    found, others = set(), set()
    names_, numbers_ = (1, 1) if from_the_first else (_FEW_NAMES, _FEW_NUMBERS)
    for i, name in enumerate(names):
        rows, different = counts[f"{i}"], counts[f"{i} different"]
        if different == rows and not (
            alone and rows
        ):  # each is there once, so rows and people are the same number
            continue
        if name in comes or like(name, _is_code):
            found.add(name)
        elif like(name, data.names_rows) and not like(name, _is_word):
            others.add(name)
        elif schema[name].is_numeric():
            # Beside a column that says who, one with zeros says how many: nobody is number 0.
            amount = data.counts_things(lf, name) or (said and counts[f"{i} none"])
            flag = different <= 2 and counts[f"{i} none"]  # 0 and 1 say whether it is one
            if different >= numbers_ and not amount and not flag:
                found.add(name)
        elif schema[name] != pl.Boolean and different >= names_ and not data.names_kinds(lf, name):
            found.add(name)
    return found, others


def people(store: Store, table: str, unknown: bool | None = None) -> list[str]:
    """The columns by which people are counted: those that say who a row is about, where several rows can be about the
    same one. What nobody said, but the names and values of a column do, counts too. With `unknown`, as for every
    assistant, columns count if there is nothing better that hold a few names under a word for people, or many codes or
    names under any word: they could be people."""
    unknown = least(store) is not None if unknown is None else unknown
    manifest = store.manifest()
    split = manifest.get("active_split")
    state = json.dumps(
        [str(store.path), table, split, manifest["tables"], bool(ACTOR.get()), unknown],
        sort_keys=True,
        default=str,
    )
    if (found := _kept.get(state)) is not None:
        return found
    lf, _ = data.scoped_scan(store, table)
    schema = lf.collect_schema()
    said = sorted(c for c in who(store, table) if c in schema)
    repeats = [(pl.col(c).count() > pl.col(c).drop_nulls().n_unique()).alias(c) for c in said]
    more = lf.select(repeats).collect(engine="streaming").row(0, named=True) if said else {}
    found = sorted({c for c in said if more[c]} | guessed(store, table))
    if unknown and not found:
        found = sorted(guessed(store, table, from_the_first=True))
    if unknown and not found:
        found = _could_be_people(lf, {*stands_for(store, table), *said, ROW})
    if len(_kept) > 200:
        _kept.clear()
    _kept[state] = found
    return found


_kept: dict[str, list[str]] = {}


# Codes with a digit in them, addresses, and names of two or three words: what a person is called in a table.
_CALLED = r"^\S*\d\S*$|^\S+@\S+$|^\p{Lu}\S+(?: \p{Lu}\S*){1,2}$"
_MEASURED = r"^\d+[.,:/ -][\d.,:/ -]*$"  # a date, a time or an amount, kept as text
_MANY = 20  # with fewer different ones, a column of codes holds kinds, such as wards


def _could_be_people(lf: pl.LazyFrame, settled: set[str]) -> list[str]:
    """Columns of many codes or names that come back in several rows, of which nobody knows what they stand for."""
    schema = lf.collect_schema()
    texts = [
        c for c, kind in schema.items() if kind == pl.String and c not in settled and not _OF_KINDS.search(c)
    ]
    if not texts:
        return []
    asked = [
        pl.struct(
            pl.col(c).count().alias("rows"),
            pl.col(c).drop_nulls().n_unique().alias("different"),
            (one.str.contains(_CALLED) & ~one.str.contains(_MEASURED)).mean().alias("called"),
        ).alias(c)
        for c, one in ((c, pl.col(c).drop_nulls().unique()) for c in texts)
    ]
    found = lf.select(asked).collect(engine="streaming").row(0, named=True)
    return sorted(c for c, n in found.items() if _MANY <= n["different"] < n["rows"] and n["called"] > 0.5)


def is_imported(store: Store, table: str) -> bool:
    """Whether a person has to say who a table is about. One that was made from others follows what they said there, but
    not for columns that a query got from a database."""
    tables, meta = store.manifest()["tables"], data.table_meta(store, table)
    return "live" in meta["source"] or not any(t in tables and t != table for t in behind(meta))


def _answered(store: Store, table: str) -> set[str] | None:
    """The columns of the file that a person saw when they said which ones identify people, or None: nobody said it yet."""
    asked = store.manifest()["tables"][table].get(ASKED)
    return None if asked is None else {*asked}


def candidates(store: Store, table: str) -> dict[str, bool]:
    """The columns of which a person says whether they name people, and whether the program thinks so: everything that
    comes back in several rows and is no measured number, and codes and names that are there once."""
    state = json.dumps(
        [str(store.path), table, store.manifest().get("active_split"), store.manifest()["tables"], ASKED],
        sort_keys=True,
        default=str,
    )
    if (kept := _kept_candidates.get(state)) is not None:
        return dict(kept)
    lf, _ = data.scoped_scan(store, table)
    schema, now = lf.collect_schema(), data.names_now(store, table)
    columns = [
        c
        for c in dict.fromkeys(now.get(c, c) for c in data.table_meta(store, table)["types"])
        if c in schema and (schema[c].is_numeric() or _is_text(schema[c]))
    ]
    about = {}
    if columns:
        asked = []
        for c in columns:
            one = pl.col(c).drop_nulls()
            facts = [one.len().alias("rows"), one.n_unique().alias("different")]
            if schema[c].is_numeric():
                facts += [
                    (one == one.round(0)).all().alias("whole"),
                    (one < 0).any().alias("below"),
                    (one == 0).any().alias("none"),
                    one.filter(one > 0).min().cast(pl.Float64).alias("first"),
                    one.max().cast(pl.Float64).alias("last"),
                ]
            else:
                each = one.cast(pl.String).unique()
                facts += [
                    each.str.contains(_MEASURED).mean().alias("measured"),
                    (each.str.contains(_FULL_NAME) | each.str.contains(_CODE)).mean().alias("called"),
                    (each.str.contains(_SHORT) & ~each.str.contains(_MEASURED)).mean().alias("short"),
                ]
            asked.append(pl.struct(facts).alias(c))
        about = lf.select(asked).collect(engine="streaming").row(0, named=True)
    said = who(store, table)
    files = _files_of_people(store, table)  # called from_file, and yet each file can be one person
    likely = {c for c in lone(store, table) if c in said or c in files or not _is_thing(c)} | {
        c for c in columns if about[c]["different"] >= FEW and _is_short(c) and _names_rows(about[c], c)
    }
    # Where nothing is called after people, each column of codes or names could be the one.
    likely = likely or {
        c for c in (*_open_names(lf, set()), *people(store, table, unknown=True)) if not _is_thing(c)
    }
    # Beside one of them there can be a second: the pupil beside the teacher, the admission beside the doctor.
    if likely:
        others = [c for c in columns if c not in likely and about[c]["different"] >= _MANY]
        likely |= {c for c in others if _could_be_second(about[c], c)}
    likely = (likely | {*columns_of_people(store, table)}) - things(store, table)
    settled = {*stands_for(store, table), *said}
    found = {
        c: c in likely
        for c in columns
        if c in likely or c in settled or (about[c]["different"] > 1 and _names_rows(about[c], c))
    }
    if len(_kept_candidates) > 200:
        _kept_candidates.clear()
    _kept_candidates[state] = found
    return dict(found)


_kept_candidates: dict[str, dict[str, bool]] = {}
NAMES_SEEN = "names_seen"  # beside it: every column there was, because the names were in sight, too
ASKED = "people_said"  # in the entry of a table: the columns of its file that a person saw when they said who it is about


def _is_text(kind: pl.DataType) -> bool:
    return kind == pl.String or isinstance(kind, pl.Categorical | pl.Enum)


def _could_be_second(about: dict, column: str) -> bool:
    """Whether a column holds many names or codes. Numbers are codes where they lie close together, unlike amounts."""
    if _is_thing(column) or not _names_rows(about, column):
        return False
    if "whole" not in about:
        return about["called"] > 0.5 or about["short"] > 0.5
    first, last = about["first"] or 0, about["last"] or 0
    return first >= 100 and last - first < 3 * about["different"]


def _names_rows(about: dict, column: str) -> bool:
    """Whether the values of a column could be names or codes of somebody, and are no measured number."""
    repeats = about["different"] < about["rows"]
    if "whole" not in about:
        return (about["measured"] or 0) <= 0.5 and (repeats or (about["called"] or 0) > 0.5)
    if not about["whole"] or about["below"]:
        return False
    if _is_code(column) or _is_short(column) or data.names_rows(column):
        return True
    if _is_amount(column) or _MEASURES.search(_plain(column)):
        return False
    # Nobody is number 0. But beside codes that begin at 1001, a 0 says that there is none.
    return repeats and not (about["none"] and (about["first"] or 0) < _MANY)


# Short words for a person or a number. They say too little to count by them unasked, but enough to be ticked.
_SHORT_FORMS = re.compile(
    r"(?:^|[^\w])(?:emp|empl|cust|pat|pers|ma|badge|login|account|acct|konto|rep|nr|no|num|nummer|number|numero|numer)"
    r"(?: (?:id|nr|no|num|number|nummer|code|key))?$|[号號]$|^(?:nr|no|num|numero|numer) [^\W\d_]+$"
)
_MEASURES = re.compile(
    r"(?:^|[^\w])(?:age|price|cost|fee|pay|income|salary|sales|revenue|amount|profit|tax|score|points|rating|weight|"
    r"height|length|width|depth|distance|temperature|pressure|speed|duration|quantity|qty|pieces|calls|area|year|month|"
    r"week|day|hour|minute|second|percent|rate|ratio)s?$"
)


def _is_short(name: str) -> bool:
    return bool(_SHORT_FORMS.search(_plain(name))) and not _is_thing(re.sub(r"[\W_]*[^\W_]+$", "", name))


def unsaid(store: Store, table: str) -> dict[str, bool] | None:
    """The columns of a table of which a person still has to say whether they name people, with what the program thinks,
    or None if they said it. An update of the table asks only about columns that are new."""
    if not is_imported(store, table):
        return None
    if (said := _answered(store, table)) is None:
        told = things(store, table)
        return {c: likely for c, likely in candidates(store, table).items() if c not in told}
    now = data.names_now(store, table)
    new = {now.get(c, c) for c in data.table_meta(store, table)["types"] if c not in said}
    if not new:
        return None
    return {c: likely for c, likely in candidates(store, table).items() if c in new} or None


def _open_names(lf: pl.LazyFrame, others: set[str]) -> list[str]:
    """Columns of codes or names that several rows share, unless the column is called after a kind of thing."""
    schema = lf.collect_schema()
    texts = [
        c
        for c, kind in schema.items()
        if (kind == pl.String or isinstance(kind, pl.Categorical | pl.Enum))
        and c not in others
        and not _is_thing(c)
        and not _OF_KINDS.search(c)
    ]
    if not texts:
        return []
    asked = []
    for c in texts:
        one = pl.col(c).cast(pl.String).drop_nulls()
        each = one.unique()
        asked.append(
            pl.struct(
                one.len().alias("rows"),
                one.n_unique().alias("different"),
                each.str.contains(_FULL_NAME).mean().alias("names"),
                (each.str.contains(_CODE) & ~each.str.contains(_MEASURED)).mean().alias("codes"),
                (each.str.contains(_SHORT) & ~each.str.contains(_MEASURED)).mean().alias("short"),
            ).alias(c)
        )
    found = lf.select(asked).collect(engine="streaming").row(0, named=True)
    return sorted(
        c
        for c, n in found.items()
        if 1 < n["different"] < n["rows"]
        and (
            n["names"] > 0.5
            or (n["different"] >= FEW and n["codes"] > 0.5)
            or (n["different"] >= FEW and n["short"] > 0.5)
        )
    )


# In scripts without capitals every short word could be a name.
_FULL_NAME = (
    r"^\p{Lu}[\p{L}.'’-]*,? (?:\p{Ll}{1,4} ){0,2}\p{Lu}[\p{L}.'’-]*(?: \p{Lu}\S*)?$"
    r"|^[\p{Lo}·][\p{Lo}\p{M}·]{1,14}(?: [\p{Lo}\p{M}·]{1,15}){0,3}$"
)
_ENDINGS = r"(?:\.[A-Za-z][A-Za-z0-9]{1,8}){1,2}$"  # of a file: .csv, .csv.gz, .sas7bdat
_NAME_PART = r"[^\W\d_a-z][^\W\d_]*"
_LIKE_A_NAME = re.compile(rf"^{_NAME_PART},? (?:[a-z]{{1,4}} ){{0,2}}{_NAME_PART}(?: {_NAME_PART})?$")
_CODE = r"^\S*\d\S*$|^\S+@\S+$"
_SHORT = r"^\S{1,30}(?: \S{1,30}){0,2}$"  # up to three words: a name of something, and no sentence


def waits(store: Store, table: str) -> dict[str, dict[str, bool]]:
    """The imported tables, this one or those it was made from, of which a person has to say who names people."""
    return {t: open_ for t in _first(store, table) if (open_ := unsaid(store, t)) is not None}


def new_names(store: Store, table: str) -> list[str]:
    """Columns that came to a table after a person said which ones identify people, by a newer file. Nobody confirmed their
    names. Projects from before these were kept have none."""
    entry = store.manifest()["tables"][table]
    if not is_imported(store, table) or unsaid(store, table) is not None or NAMES_SEEN not in entry:
        return []
    meta, now = data.table_meta(store, table), data.names_now(store, table)
    seen = {*entry[NAMES_SEEN], *entry.get(ASKED, ()), meta["source"].get("part_column")}
    return [now.get(c, c) for c in meta["types"] if c not in seen]


def confirm_names(store: Store, table: str, names: Iterable[str]) -> None:
    """Keep that a person saw these names of columns, before a file brings them to a table. Whether they name people is
    still asked."""
    names = [*names]
    if not names or not is_imported(store, table) or _answered(store, table) is None:
        return
    there = [*data.table_meta(store, table)["types"]]

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry[NAMES_SEEN] = list(dict.fromkeys([*entry.get(NAMES_SEEN, there), *names]))

    store.update(change)


def by_place(store: Store) -> dict[str, dict[str, str]]:
    """The columns of each table that an assistant hears only by place, such as "column 3": those of an imported table
    that no person has seen yet when they said who names people, also in what was made from it. A newer file can bring
    such columns to a table that was answered long ago."""
    if (store.manifest().get("assistants") or {}).get("send") == "rows":
        return {}
    shut: dict[str, list[str]] = {}
    known: set[str] = set()
    tables = store.manifest()["tables"]
    for table in tables:
        if not is_imported(store, table):
            continue
        meta, now = data.table_meta(store, table), data.names_now(store, table)
        called = [now.get(c, c) for c in meta["types"]]
        if unsaid(store, table) is None:
            later = {*new_names(store, table)}
            known |= {n for c, n in zip(meta["types"], called, strict=True) if n not in later for n in (c, n)}
            if later:
                shut[table] = called
            continue
        seen = {*tables[table].get(NAMES_SEEN, ()), *tables[table].get(ASKED, ())}
        seen |= {c for c in [meta["source"].get("part_column")] if c}  # the program called it so
        known |= {n for c in seen for n in (c, now.get(c, c))} | {*stands_for(store, table)}
        shut[table] = called
    names = {n for columns in shut.values() for n in columns} - known
    if not names:
        return {}
    called_here = {t: shut.get(t) or [*data.table_types(store, t)] for t in tables}
    placed = {t: by_place_.places(columns) for t, columns in called_here.items()}
    return {t: here for t, at in placed.items() if (here := {n: p for n, p in at.items() if n in names})}


def is_waiting(store: Store, table: str) -> bool:
    """Whether a person has to say something about this table before its numbers are sent."""
    first = _first(store, table)
    return any(_answered(store, t) is None for t in first) or any(unsaid(store, t) is not None for t in first)


def _first(store: Store, table: str) -> list[str]:
    """The imported tables behind a table, or the table itself."""
    tables, found, seen, look = store.manifest()["tables"], [], set(), [table]
    while look:
        if (name := look.pop()) in seen or name not in tables:
            continue
        seen.add(name)
        if is_imported(store, name):
            found.append(name)
        look += behind(data.table_meta(store, name))
    return sorted(found)


def question(store: Store, asks: dict[str, dict[str, bool]]) -> str:
    """What a person has to say about these tables, and where."""
    apart = {t: columns for t in asks if (columns := columns_of_people(store, t))}
    shut = closed(store).union(*apart.values())
    open_ = {t: {c: likely for c, likely in columns.items() if c not in shut} for t, columns in asks.items()}
    likely = {t: [c for c, yes in columns.items() if yes] for t, columns in open_.items()}
    command = [w for t, columns in likely.items() for w in ([f"{t}.{c}" for c in columns] or [t])]
    guess = [f"{listed(columns)} in {t}" for t, columns in likely.items() if columns]
    none = [t for t, columns in likely.items() if not columns]
    guess += [f"none in {listed(none)}"] if none else []
    others = [f"{t}.{c}" for t, columns in open_.items() for c, yes in columns.items() if not yes]
    more = f" and {len(others) - _SAID} more" if len(others) > _SAID else ""
    if ACTOR.get():
        # Its names come from the file, and the person confirms them with this answer.
        return (
            f"Nobody said yet which columns of {listed([*asks])} identify people, so only the places and types of the columns "
            "and the number of rows are sent, and no names. Ask the user, only they can answer. They answer once for all "
            "tables, under Project settings and log, or in a terminal: ithax-ml assistants shows the names of the columns "
            f"and what to type.{' ' + APART.format(listed([*apart])) if apart else ''}"
        )
    return " ".join(
        [
            f"Nobody said yet which columns of {listed([*asks])} identify people, so only the types of the columns and the number of "
            f"rows are sent. Ask the user, only they can answer. It looks like: {'; '.join(guess)}.",
            *([f"These come back in several rows too: {', '.join(others[:_SAID])}{more}."] if others else []),
            *([APART.format(listed([*apart]))] if apart else []),
            NAMES,
            "They answer once for all tables, under Project settings and log, or with: "
            f"{typed.command(store, 'assistants', '--people', *command)}. A table without a column behind it has none that identifies people.",
        ]
    )


APART = "{} may have a column for each person. Their names are not sent."
NAMES = (
    "With the answer an assistant also gets the names of the columns, which stand in the first row of a file. If that row "
    "holds data instead, import the file again and set the row with the column names to 0."
)
_SAID = 12  # so many columns are named in a question, the others are on the page


def columns_of_people(store: Store, table: str) -> list[str]:
    """Columns that are called like people, such as those of a class list with the marks of each pupil in a column of
    its own. Every number about such a column is one about a single person."""
    types, shut = (
        data.table_types(store, table),
        (store.manifest().get("assistants") or {}).get("never") or [],
    )
    if not is_imported(store, table) or _answered(store, table) is not None:
        return []
    return called_like_people(c for c, kind in types.items() if kind in NUMERIC_TYPES and c not in shut)


def called_like_people(columns: Iterable[str]) -> list[str]:
    """The names of columns that are those of people, if there are several and most of them can be nothing else."""
    found = [c for c in columns if _LIKE_A_NAME.search(c)]
    told = [c for c in found if not any(_is_thing(w) or _MEASURES.search(_plain(w)) for w in c.split())]
    return found if len(found) >= 3 and len(told) > len(found) / 2 else []


def lone(store: Store, table: str) -> set[str]:
    """Every column that identifies people, also in a list with one row for each of them."""
    named_ = _guess(store, table, frozenset(), True, alone=True)[0]
    lf, _ = data.scoped_scan(store, table)
    schema = lf.collect_schema()
    others = {*stands_for(store, table), *who(store, table), *named_}
    texts = [c for c, kind in schema.items() if kind == pl.String and c not in others and not _is_thing(c)]
    if texts:
        full = lf.select(
            (pl.col(c).drop_nulls().str.contains(_FULL_NAME).mean() > 0.5).alias(c) for c in texts
        )
        named_ |= {c for c, yes in full.collect(engine="streaming").row(0, named=True).items() if yes}
    return named_ | _files_of_people(store, table) | names_people(store, table)


def _files_of_people(store: Store, table: str) -> set[str]:
    """The column with the file or sheet of each row, if most are called after people, such as Anna Hansen.csv."""
    column = data.table_meta(store, table)["source"].get("part_column")
    column = data.names_now(store, table).get(column, column)
    lf, _ = data.scoped_scan(store, table)
    if column is None or lf.collect_schema().get(column) != pl.String:
        return set()
    parts = lf.select(pl.col(column).drop_nulls().unique()).collect(engine="streaming")[column]
    parts = parts.str.replace(r"^.*\.[A-Za-z0-9]+, ", "").str.replace(_ENDINGS, "")
    return {column} if (parts.str.contains(_FULL_NAME).mean() or 0) > 0.5 else set()


def names_people(store: Store, table: str) -> set[str]:
    """Every column that says, or seems to say, who a row is about. An assistant changes nothing about them."""
    return who(store, table) | {*people(store, table, unknown=True)}


def named(store: Store) -> dict[str, dict[str, bool]]:
    """The columns of each table of which a person can say whether they name people, and what holds today: what they
    said, or else what the program thinks."""
    out = {}
    for table in store.manifest()["tables"]:
        if is_imported(store, table):
            found = candidates(store, table)
            if _answered(store, table) is not None:
                counted_ = {*who(store, table), *people(store, table, unknown=True)}
                new = unsaid(store, table) or {}
                found = {c: new.get(c, c in counted_) for c in found}
        else:
            known, no = names_people(store, table), things(store, table)
            found = {c: c not in no for c in sorted(known | set(stands_for(store, table)))}
        if found or is_imported(store, table):
            out[table] = found
    return out


def answer(store: Store, people_: Iterable[str] = (), things_: Iterable[str] = ()) -> None:
    """Keep what a person said about columns, each written as `table.column`: those of `people_` name people, those of
    `things_` name shops, machines or other things. What was said before about other columns stays.

    `people_` answers for its tables as a whole. A column there that is left out and looks as if it names people goes on
    counting as one. The name of a table alone says that no column of it identifies people."""
    tables = store.manifest()["tables"]
    people_, things_ = [*people_], [*things_]
    alone = {name for name in people_ if name in tables}
    persons = {_of_table(store, name) for name in people_ if name not in tables}
    no = {_of_table(store, name) for name in things_}
    if both := sorted(persons & no):
        raise PipelineError(f"Say either people or things about '{both[0][1]}', not both.", "usage")
    if both := sorted(alone & {t for t, _ in persons}):
        raise PipelineError(
            f"'{both[0]}' alone says that no column of it identifies people. Leave it out.", "usage"
        )

    said: dict[str, dict[str, str]] = {}
    for found, what in ((persons, PERSON), (no, THING)):
        for table, column in found:
            said.setdefault(table, {})[column] = what
    apart, seen, names = [], {}, {}
    for table in {*alone, *(t for t, _ in persons), *(t for t, _ in no)}:
        if not is_imported(store, table):
            continue
        mine, whole = said.setdefault(table, {}), table in alone or any(t == table for t, _ in persons)
        singles = columns_of_people(store, table)
        left = PERSON if whole and table not in alone else THING
        apart += [c for c in singles if mine.get(c, left) == PERSON]
        for c in singles:
            mine.pop(c, None)
        open_ = unsaid(store, table) or {}
        if not whole and open_.keys() - mine.keys():
            continue  # the others are still open
        lf, _ = data.scoped_scan(store, table)
        settle = {*lone(store, table), *_open_names(lf, set()), *_could_be_people(lf, set())}
        for column, likely in open_.items():
            if likely and column not in singles:
                mine.setdefault(column, THING if table in alone else PERSON)
            elif column in settle:
                mine.setdefault(column, THING)
        # A column in which each value is there once, and that holds no codes, is asked about when that changes.
        now, asked = data.names_now(store, table), candidates(store, table)
        once = [c for c in lf.collect_schema() if c not in asked and c in now.values()]
        counts = [(pl.col(c).count() == pl.col(c).drop_nulls().n_unique()).alias(c) for c in once]
        found = lf.select(counts).collect(engine="streaming").row(0, named=True) if once else {}
        rows = {c for c, yes in found.items() if yes}
        rows -= {c for t, c in persons | no if t == table}  # a person spoke about these already
        names[table] = [*data.table_meta(store, table)["types"]]
        seen[table] = [c for c in names[table] if now.get(c, c) not in rows]

    def change(manifest: dict) -> None:
        for table, answers in said.items():
            if answers:
                kept = manifest["tables"][table].setdefault("stands_for", {})
                kept |= answers
        for table, columns in seen.items():
            entry = manifest["tables"][table]
            entry[ASKED] = list(dict.fromkeys([*entry.get(ASKED, ()), *columns]))
            entry[NAMES_SEEN] = list(dict.fromkeys([*entry.get(NAMES_SEEN, ()), *names[table]]))
        if apart:
            section = manifest.setdefault("assistants", {})
            section["never"] = list(dict.fromkeys([*(section.get("never") or []), *apart]))

    store.update(change)


def as_it_looks(store: Store) -> None:
    """Answer for every table that waits what the program thinks. For data that the program made itself."""
    open_ = {t: c for t in store.manifest()["tables"] for t, c in waits(store, t).items()}
    if wanted := [
        w for t, cs in open_.items() for w in ([f"{t}.{c}" for c, yes in cs.items() if yes] or [t])
    ]:
        answer(store, wanted)


def _of_table(store: Store, name: str) -> tuple[str, str]:
    """The table and the column of `table.column`. Without a table, the only one that has such a column."""
    tables = {t: data.table_types(store, t) for t in store.manifest()["tables"]}
    for table, types in tables.items():
        if name.startswith(f"{table}.") and (column := name[len(table) + 1 :]) in types:
            return table, column
    holding = [t for t, types in tables.items() if name in types]
    if len(holding) == 1:
        return holding[0], name
    if holding:
        raise PipelineError(
            f"Several tables have a column '{name}'. Say which one, such as {holding[0]}.{name}.", "usage"
        )
    raise PipelineError(f"No table has a column '{name}'. Write it as TABLE.COLUMN.", "column_missing")


def persons(store: Store, table: str) -> set[str]:
    """Columns of which a person said that they name people."""
    return {c for c, a in stands_for(store, table).items() if a == PERSON}


def things(store: Store, table: str) -> set[str]:
    """Columns of which a person said that they stand for things, such as shops, and not for people."""
    return {c for c, a in stands_for(store, table).items() if a == THING}


# ---- groups

# The counts of people that the numbers of one call rest on. Every function below adds what it counted. The gate sends
# a number about groups only when there is such a count: see `gate.NUMBERS`.
COUNTS: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar("COUNTS", default=None)


def in_file(store: Store, columns: list[str]) -> list[str]:
    """The columns of a file, not yet imported, that name people, by what a person said about tables with such columns.
    A file with a column that nobody said anything about is refused: nobody knows who its rows are about."""
    known, found = set(), set()
    for table in store.manifest()["tables"]:
        if not is_waiting(store, table):
            known |= {*data.table_types(store, table), *data.table_meta(store, table)["types"]}
            now = who(store, table)
            found |= now | {old for old, name in data.names_now(store, table).items() if name in now}
    if new := [c for c in columns if c not in known]:
        raise PipelineError(
            f"Nobody said yet which columns of this file identify people: {len(new):,} of its {len(columns):,} columns "
            f"{'is' if len(new) == 1 else 'are'} in no table that a person answered for. Import the file first. Then "
            "ask the user: they answer once, under Project settings and log.",
            "not_sent",
        )
    return [c for c in columns if c in found]


def note(table: str, by: Iterable[Any] = (), left_out: bool = False) -> None:
    """The people behind the numbers of this call were counted: in `by` groups, or all of them."""
    if (counts := COUNTS.get()) is not None:
        note = {"table": table, "by": [str(b) for b in by], "left_out": left_out}
        if note not in counts:
            counts.append(note)


def least(store: Store) -> int | None:
    """The smallest group that whoever asks may hear a number about. None for a person: they see every row."""
    from . import holds, report

    if not ACTOR.get() or (store.manifest().get("assistants") or {}).get("send") == "rows":
        return None
    return holds.settings_of(report.words(store))["smallest"]


def different(people: Iterable[str], known: pl.Expr | None = None) -> pl.Expr:
    """How many different people there are, or rows where nobody says who they are about."""
    if known is None:
        return pl.min_horizontal(pl.len(), *(pl.col(p).n_unique() for p in people))
    return pl.min_horizontal(known.sum(), *(pl.col(p).filter(known).n_unique() for p in people))


def size(people: Iterable[str], known: pl.Expr | None = None) -> pl.Expr:
    """How many people stand behind a number about these rows. Where one of them has more than half of the rows, the
    number says what that one is like, so it counts as 1."""
    people = list(people)
    rows = pl.len() if known is None else known.sum()
    found = different(people, known).cast(pl.Int64)
    for p in people:
        there = pl.col(p).is_not_null() if known is None else pl.col(p).is_not_null() & known
        most = pl.col(p).filter(there).value_counts(name="__n").struct.field("__n").max().fill_null(0)
        found = pl.when(most.cast(pl.Int64) * 2 > rows).then(1).otherwise(found)
    return found.cast(pl.Int64)


def thin(store: Store, table: str, lf: pl.LazyFrame, columns: Iterable[str] | None = None) -> set[str]:
    """The columns in which only a few people have a value. Any number about such a column tells of them."""
    fewest = least(store)
    schema = lf.collect_schema()
    columns = [c for c in columns or schema if c in schema]
    if fewest is None or not columns:
        return set()
    who_ = [c for c in people(store, table) if c in schema]
    known = {c: there(c, schema) for c in columns}
    blanks = lf.select(k.not_().sum().alias(c) for c, k in known.items()).collect(engine="streaming")
    some = [c for c in columns if blanks[c][0]]  # a column without blanks has as many people as the table
    if not some:
        return set()
    found = lf.select(size(who_, known[c]).alias(c) for c in some).collect(engine="streaming")
    return {c for c in some if 0 < found[c][0] < fewest}


def there(column: str, schema: pl.Schema) -> pl.Expr:
    there = pl.col(column).is_not_null()
    return there & pl.col(column).is_not_nan() if schema[column].is_float() else there


def on_both_sides(
    store: Store, table: str, lf: pl.LazyFrame, column: str, marks: Sequence[tuple[pl.Expr | None, Any]]
) -> list[bool]:
    """For each quantile, whether enough people have a value up to it and enough from it on. Otherwise it is the value
    of one of a few people. A mark is the rows that it is about, or None for all, and the quantile."""
    fewest = least(store)
    if fewest is None or not marks:
        return [True] * len(marks)
    schema = lf.collect_schema()
    who_ = [c for c in people(store, table) if c in schema]
    value = pl.col(column)
    value = (value.to_physical() if schema[column].is_temporal() else value).cast(pl.Float64).fill_nan(None)
    sides = []
    for i, (rows, at) in enumerate(marks):
        # An answer rounds its numbers, so the value itself may lie just beyond the one that is said.
        room = 0.0 if at is None else abs(at) * ROUNDED
        for side, far in (("low", value <= (at or 0) + room), ("high", value >= (at or 0) - room)):
            far = far if rows is None else far & rows
            sides.append(different(who_, far.fill_null(False)).alias(f"{side} {i}"))
    found = lf.select(sides).collect(engine="streaming").row(0, named=True)
    return [
        at is None or min(found[f"low {i}"], found[f"high {i}"]) >= fewest for i, (_, at) in enumerate(marks)
    ]


def ends(store: Store, table: str) -> dict[str, tuple[Any, Any, pl.Series]]:
    """For each column of numbers or dates: from where on enough people lie below, up to where enough lie above, and
    the values outside of that. Each of those is known of one of the few people at an end."""
    fewest = least(store) or 5
    lf = data.scoped_scan(store, table, "all")[0]
    schema = lf.collect_schema()
    measured = [c for c, kind in schema.items() if c != ROW and (kind.is_numeric() or kind.is_temporal())]
    if not measured:
        return {}
    values = [pl.col(c).fill_nan(None) if schema[c].is_float() else pl.col(c) for c in measured]
    marks: dict[str, tuple[Any, Any]] = {}
    few: set[str] = set()
    for who_ in [[p] for p in people(store, table) if p in schema] or [[]]:
        one = lf.select(*who_, *(v for c, v in zip(measured, values, strict=True) if c not in who_))
        lows, highs = one, one
        if who_:  # the lowest and the highest value of each person, and then those of the fifth
            lows = one.group_by(who_).agg(pl.exclude(who_).min())
            highs = one.group_by(who_).agg(pl.exclude(who_).max())
        own = [c for c in measured if c not in who_]
        if not own:
            continue
        low = lows.select(pl.col(c).drop_nulls().bottom_k(fewest).max() for c in own)
        high = highs.select(pl.col(c).drop_nulls().top_k(fewest).min() for c in own)
        low, high = (x.collect(engine="streaming").row(0, named=True) for x in (low, high))
        behind = one.select(
            different(who_, pl.col(c).is_not_null()).alias(c) if who_ else pl.col(c).count() for c in own
        )
        behind = behind.collect(engine="streaming").row(0, named=True)
        for c in own:
            if low[c] is None:
                continue
            if behind[c] < fewest:  # every value is that of one of a few
                few.add(c)
            old = marks.get(c, (low[c], high[c]))
            marks[c] = (max(old[0], low[c]), min(old[1], high[c]))
    out = {}
    for c, (low, high) in marks.items():
        value = pl.col(c)
        far = lf.select(c).filter(pl.lit(True) if c in few else (value < low) | (value > high))
        far = far.unique().head(MANY_ENDS)
        out[c] = (low, high, far.collect(engine="streaming")[c].drop_nulls())
    return out


MANY_ENDS = 100_000
ROUNDED = 5e-4  # four digits, as in "missing filled with 3070"


def enough(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    keys: Iterable[pl.Expr | str],
    known: pl.Expr | None = None,
    sets: Sequence[pl.LazyFrame] = (),
) -> pl.LazyFrame:
    """The rows without the groups of a few people. **Everything that groups rows calls this first**, with the same keys
    and before it takes columns away. So an average, a sentence, a panel or a report never sees such a group.

    A person sees every group: then these are the same rows. `known` says which rows have a value to work with. With
    `sets`, such as the rows before and after a day, a group must be large enough in each of them that has it."""
    fewest = least(store)
    if fewest is None:
        return lf
    names = [k if isinstance(k, str) else k.meta.output_name(raise_if_undetermined=False) for k in keys]
    keys = [(pl.col(k) if isinstance(k, str) else k).alias(f"__key {i}") for i, k in enumerate(keys)]
    schema = lf.collect_schema()
    who_ = [c for c in people(store, table) if c in schema]
    if keys:
        rows = pl.len() if known is None else known.sum()
        found = [part.group_by(keys).agg(__n=size(who_, known), __rows=rows) for part in sets or (lf,)]
        small = _with_company(pl.concat(found).collect(engine="streaming"), fewest)
        note(table, names, bool(small.height))
        if not small.height:
            return lf
        kept = lf.with_columns(keys).join(
            small.lazy(), on=small.columns, how="anti", nulls_equal=True, maintain_order="left"
        )
        kept = kept.drop(small.columns)
        if kept.select(pl.len()).collect(engine="streaming").item():
            return kept
    elif lf.select(size(who_, known)).collect(engine="streaming").item() >= fewest:
        note(table)
        return lf
    raise PipelineError(few(store, table, fewest), "not_sent")


def _with_company(groups: pl.DataFrame, fewest: int) -> pl.DataFrame:
    """The groups to leave out: those of a few people, and as many others as it takes that a small one cannot be worked
    out from a total. `groups`: the keys, with `__n` people and `__rows` rows."""
    from . import holds

    keys = groups.columns[:-2]
    groups = groups.group_by(keys).agg(pl.col("__n").min(), pl.col("__rows").sum()).sort(keys)
    few_ = [i for i, n in enumerate(groups["__n"]) if n < fewest]
    if not few_:
        return groups.head(0).select(keys)
    gone, counts = set(few_), groups["__rows"].to_list()
    if len(keys) > 1 and groups.height <= MOST_CELLS:
        lines = [tuple(map(repr, line)) for line in groups.select(keys).iter_rows()]
        # A label that is left out where it stands alone has no total that anybody hears.
        unheard = [
            _with_company(groups.group_by(k).agg(pl.col("__n", "__rows").sum()), fewest)[k] for k in keys
        ]
        gone = holds._alike(lines, counts, gone, tuple({repr(v) for v in one} for one in unheard))
    elif len(keys) > 1:
        gone = _in_twos(groups.select(keys), counts, gone)
    # What all of them have together must be about enough people as well.
    people_, others = (
        groups["__n"].to_list(),
        sorted(set(range(groups.height)) - gone, key=lambda i: counts[i]),
    )
    held = sum(people_[i] for i in gone)
    while others and (held < fewest or len(gone) < 2):
        gone.add(others[0])
        held += people_[others.pop(0)]
    return groups.select(keys)[sorted(gone)]


MOST_CELLS = 2_000  # more groups by two or three labels are checked in a simpler way


def _in_twos(keys: pl.DataFrame, counts: list[int], gone: set[int]) -> set[int]:
    """At least two groups are left out under every label, so that its total does not tell the one."""
    gone, lines = set(gone), [keys[c].to_list() for c in keys.columns]
    while True:
        before = len(gone)
        for labels_ in lines:
            under: dict[Any, list[int]] = {}
            for i, label in enumerate(labels_):
                under.setdefault(label, []).append(i)
            for places in under.values():
                left = sorted((i for i in places if i not in gone), key=lambda i: counts[i])
                if len(places) - len(left) == 1 and left:
                    gone.add(left[0])
        if len(gone) == before:
            return gone


def labels(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    columns: Iterable[str],
    groups: Iterable[str] = (),
    counts: Iterable[str] = (),
) -> pl.LazyFrame:
    """The rows with a blank in place of every label that only a few people share: for work that looks at many columns
    at once, such as links, factors and descriptions. `groups` are those whose groups are compared, also when they hold
    numbers: then a small one cannot be worked out from the others. `counts`: the same, where only rows are counted."""
    return without(lf, rare(store, table, lf, columns, groups, counts))


def rare(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    columns: Iterable[str],
    groups: Iterable[str] = (),
    counts: Iterable[str] = (),
) -> dict[str, pl.Series]:
    """For each of these columns the labels that whoever asks must not hear about."""
    fewest = least(store)
    if fewest is None:
        return {}
    groups, wanted = set(groups), list(dict.fromkeys([*columns, *groups, *counts]))
    schema, all_kinds, found = lf.collect_schema(), {*groups, *counts}, {}
    who_ = [c for c in people(store, table) if c in schema]
    for column in wanted:
        kind = schema.get(column)
        words = kind in (pl.String, pl.Boolean) or isinstance(kind, pl.Categorical | pl.Enum)
        if kind is None or column in who_ or not (words or column in all_kinds):
            continue
        sizes = lf.group_by(column).agg(__n=size(who_), __rows=pl.len()).collect(engine="streaming")
        lone = sizes.filter(pl.col("__n") < fewest) if column not in groups else _with_company(sizes, fewest)
        if (small := lone[column].drop_nulls()).len():
            found[column] = small
    note(table, wanted, bool(found))
    return found


def without(lf: pl.LazyFrame, labels: dict[str, pl.Series]) -> pl.LazyFrame:
    """The rows with a blank in place of these labels."""
    there = lf.collect_schema()
    return lf.with_columns(
        pl.when(~pl.col(c).is_in(small.implode())).then(pl.col(c)).alias(c)
        for c, small in labels.items()
        if c in there
    )


def left_out() -> str:
    """Why so few groups are left to compare in this call, if small ones were left out before."""
    if not any(one["left_out"] for one in COUNTS.get() or ()):
        return ""
    return (
        " Groups of a few people were left out before, and one more where a total would tell about them. "
        "Name the groups to compare."
    )


def is_enough(store: Store, table: str, lf: pl.LazyFrame, known: pl.Expr | None = None) -> bool:
    """Whether a number about these rows is about enough people for whoever asks."""
    try:
        enough(store, table, lf, [], known)
    except PipelineError:
        return False
    return True


def classes(
    store: Store, table: str, lf: pl.LazyFrame, value: pl.Expr, edges: Sequence[float], by: str | None = None
) -> list[float]:
    """The ends of the classes of a histogram, joined until each has enough people, for each group of `by`."""
    fewest = least(store)
    if fewest is None or len(edges) < 3:
        return list(edges)
    who_ = [c for c in people(store, table) if c in lf.collect_schema()]
    inner = list(edges[1:-1])
    at = {"__at": _place(value, inner), "__by": pl.col(by) if by else pl.lit(0)}
    read = lf.filter(value.is_not_null() & value.is_between(edges[0], edges[-1]))
    # For each group, a list of the classes: the people in each, by every column that names them, or its rows.
    groups: dict[Any, list[list]] = {}
    marks = who_ or [None]
    for number, mark in enumerate(marks):
        inside = pl.len() if mark is None else pl.col(mark).unique()
        for place, group, held in (
            read.group_by(**at).agg(__in=inside).collect(engine="streaming").iter_rows()
        ):
            places = groups.setdefault(group, [[() for _ in marks] for _ in range(len(edges) - 1)])
            places[place][number] = held
    ends, start, together = [edges[0]], 0, {}
    for i in range(1, len(edges)):
        for group, places in groups.items():
            so_far = together.setdefault(group, [0 if m is None else set() for m in marks])
            for number, held in enumerate(places[i - 1]):
                if marks[number] is None:
                    so_far[number] += held or 0
                else:
                    so_far[number].update(held)
        sizes = [min(n if isinstance(n, int) else len(n) for n in held) for held in together.values()]
        if any(sizes) and all(n == 0 or n >= fewest for n in sizes):
            ends.append(edges[i])
            start, together = i, {}
    note(table, [by or "classes"])
    if start < len(edges) - 1:  # what is left at the end joins the last class
        ends = [*ends[:-1], edges[-1]] if len(ends) > 1 else [edges[0], edges[-1]]
    return ends


def _place(value: pl.Expr, inner: list[float]) -> pl.Expr:
    """The number of the class of a value. The last class holds its upper end, as NumPy counts."""
    return pl.sum_horizontal([pl.lit(0), *((value >= edge).cast(pl.Int32) for edge in inner)])


def few(store: Store, table: str, fewest: int) -> str:
    """Why nothing is left, and how a person can change that."""
    told = [c for c in people(store, table) if c not in closed(store)]
    unit = f"different {told[0]}" if told else "rows"
    alone = ", or one of them has more than half of the rows" if told else ""
    return f"No group here has at least {fewest} {unit}{alone}. {way_out(store, table)}"


def way_out(store: Store, table: str, column: str | None = None) -> str:
    """How a person can allow what was refused."""
    counted_by = [column] if column else people(store, table)
    shut, others = closed(store), people(store, table)
    can_be_told = {*named(store).get(table, ())} - shut
    if not can_be_told.intersection(counted_by):
        return ALLOW
    # A command opens its column to assistants, so there is one only where no other column can be meant.
    known = [c for c in dict.fromkeys([*counted_by, *others]) if c in can_be_told]
    if len(known) > 1:
        return (
            f"{listed(known)} count as people. If one of them is a thing, such as a shop or a machine, the user can "
            "decide that under Project settings and log."
        )
    return (
        f"If each {known[0]} is a thing, such as a shop or a machine, and not a person, the user can say so under "
        f"Project settings and log, or with: {typed.command(store, 'assistants', '--things', f'{table}.{known[0]}')}"
    )


_COPY = re.compile(r" \(\d+\)$")  # what `data.column_names` puts behind a name that a file has twice


def _alike(name: object) -> str:
    """A name without capital letters and spaces around it: `Income ` is `income`."""
    return " ".join(unicodedata.normalize("NFKC", str(name or "")).split()).casefold()


def _same(names: Iterable[object], shut: Iterable[str]) -> set[str]:
    """Those of these names that are a closed one, also in another spelling or as its second column."""
    known = {_alike(c) for c in shut}
    return {str(n) for n in names if n and not known.isdisjoint((_alike(n), _alike(_COPY.sub("", str(n)))))}


def spelled(names: Iterable[object], shut: Iterable[str]) -> set[str]:
    """Those of these names that have a closed one in them, in any spelling: `Net income` and `income (EUR)`, but not
    `incomes`. The gate finds a closed name in a text in the same way."""
    if not (known := {k for c in shut if (k := _alike(c))}):
        return set()
    found = re.compile("|".join(rf"(?<!\w){re.escape(k)}(?!\w)" for k in known))
    return {str(n) for n in names if n and found.search(_alike(n))}


def closed(store: Store) -> set[str]:
    """The columns that a person closed to assistants, by every name that they have in a table of this project, and
    the columns whose name has one of these in it."""
    shut = set((store.manifest().get("assistants") or {}).get("never") or [])
    if not shut:
        return shut
    tables = store.manifest()["tables"]
    every = {c for t in tables for c in (*data.table_types(store, t), *data.derived_columns(store, t))}
    every |= {c for t in tables for c in data.table_meta(store, t)["types"]}
    while True:
        shut = _closed_by_origin(store, shut)
        if not (more := spelled(every, shut) - shut):
            return shut
        shut |= more


def _closed_by_origin(store: Store, never: set[str]) -> set[str]:
    """These columns by every name that they have in a table of this project."""
    tables = store.manifest()["tables"]
    found: dict[str, set[str]] = {}

    def of(table: str) -> set[str]:
        if table in found:
            return found[table]
        found[table] = set()  # a table can be made from an older one of the same name
        meta, steps = data.table_meta(store, table), tables[table]["steps"]
        out = spelled([*meta["types"], *data.derived_columns(store, table)], never)
        for column, made in (meta["source"].get("made") or {}).items():
            if any(t in tables and t != table and c in of(t) for t, c in made["from"]):
                out.add(column)
        for t in behind(meta):
            if t in tables and t != table and not meta["source"].get("made"):
                out |= of(t) & set(meta["types"])
        now = dict.fromkeys(meta["types"]) | names_after(steps, meta["types"])
        for number in range(len(steps) + 1):  # also a name that lies between the first and the last
            then = names_after(steps[:number], meta["types"])
            shut = spelled((then.get(c, c) for c in meta["types"]), never)
            out |= {now[c] for c in meta["types"] if then.get(c, c) in shut or c in out}
        found[table] = out
        return out

    return never.union(*(of(t) for t in tables))


def once_called(store: Store, table: str, shut: set[str]) -> set[str]:
    """These columns with every name that they had in a table. A run or a test keeps the names of its day."""
    entry = store.manifest()["tables"].get(table)
    if entry is None:
        return shut
    types, steps = data.table_meta(store, table)["types"], entry["steps"]
    now = dict.fromkeys(types) | names_after(steps, types)
    here = [c for c in types if (now[c] or c) in shut or c in shut]
    then = [names_after(steps[:n], types) for n in range(len(steps) + 1)]
    return shut.union(here, *({t.get(c, c) for c in here} for t in then))


def left_open(store: Store, columns: Iterable[str]) -> list[str]:
    """The columns that a tool may choose by itself: for an assistant, without the closed ones."""
    shut = closed(store) if ACTOR.get() else ()
    return [c for c in columns if c not in shut]


def renamed(manifest: dict, old: dict[str, str], new: dict[str, str]) -> None:
    """A closed column stays closed under its new name. `old` and `new`: {name in the file: name}."""
    never = (manifest.get("assistants") or {}).get("never") or []
    shut = spelled(old.values(), never)
    more = [new[c] for c, name in old.items() if name in shut and new.get(c, name) not in never]
    if more:
        manifest["assistants"]["never"] = [*never, *dict.fromkeys(more)]


def check_closed(
    store: Store,
    source: dict,
    columns: Collection[str],
    options: dict,
    path: str | Path | None = None,
    top: Iterable = (),
) -> None:
    """Refuse to read a file for an assistant in a way that hides a closed column: with other names for the columns, or
    with a query, its values would be there under a name that nobody closed. `source` says the `name` of the file and its
    `sha256`, which is only worked out from `path` where it is needed. `top` has the first rows as they stand in the file."""
    path = Path(path).resolve() if path else None
    if (never := closed(store)) and _is_hidden(path, columns, options, top, never):
        raise _hides(source)
    for file in sorted([*store.path.parent.glob("*/project.toml"), store.path.parent / "project.toml"]):
        try:
            if not file.is_file():
                continue
            other = Store(file.parent)
            tables = other.manifest()["tables"]
            if not (shut := closed(other)):
                continue
            for name, entry in tables.items():
                was = data.table_meta(other, name)
                now = names_after(entry["steps"], was["types"])
                mine = {c for c in was["types"] if {c, now.get(c, c)} & shut}
                if not mine - _same(mine, columns):
                    continue
                if "sha256" not in source and path:
                    source = {**source, "sha256": core.sha256_file(path)}
                place = (entry.get("place") or {}).get("path")
                files = was["source"].get("files") or []  # a table can come from several
                same = source.get("sha256") in {was["source"].get("sha256"), *(f["sha256"] for f in files)}
                names = {was["source"].get("name"), *(f.get("file", f["name"]) for f in files)}
                named = source.get("name") in names or (
                    path is not None and place is not None and Path(place) == path
                )
                if not (same or named):
                    continue
                if not options.get("sql"):
                    parts = [
                        m.get("source", {}).get("part") or m.get("options", {}).get("sheet")
                        for m in (was, {"source": source, "options": options})
                    ]
                    if all(parts) and parts[0] != parts[1]:  # another sheet of the workbook
                        continue
                    if not same and {*was["types"]} & {
                        *columns
                    }:  # a newer file that no longer has the column
                        continue
                raise _hides(source)
        except _Closed:
            raise
        except (PipelineError, OSError, KeyError, ValueError):  # a project that cannot be read
            continue


class _Closed(PipelineError):
    """Told apart from the faults of other projects, which are passed over."""


def _hides(source: dict) -> _Closed:
    return _Closed(
        f"{source.get('name') or 'This file'} has a column that is closed to assistants, and it would not be found "
        "under its name. Read the file in the usual way, or as it was read before. A person can import it in another "
        "way.",
        "closed",
    )


def _may_be_names(rows: Iterable[Sequence]) -> set[str]:
    """What the first rows of a file could call its columns: each cell, and two rows that make the names together."""
    rows = [list(row) for row in rows]
    found = {str(v) for row in rows for v in row if v is not None}
    return found.union(*(reading.joined_names(two) for two in itertools.pairwise(rows)))


def _with_closed(rows: Iterable[Sequence], columns: Collection[str], never: set[str]) -> set[str]:
    """Names with a closed one in them, in the first rows of a file. Only rows that look like names count, because a
    title or a remark can have the word too. The rows come as each separator divides them, so a cell can also be a piece
    of a name, or hold several: neither is a name that the columns lack."""
    known = [_alike(c) for c in columns]
    shut = [_alike(c) for c in spelled(columns, never)]

    def lacks(cell: str) -> bool:
        one = _alike(cell)
        several = any(sign in cell for sign in reading.SEPARATORS) and any(c in one for c in shut)
        return not several and not any(one in c for c in known)

    found: set[str] = set()
    for row in rows:
        cells = [str(v) for v in row if v not in (None, "")]
        if len(cells) > 1 and 2 * sum(bool(reading.DATA.fullmatch(c)) for c in cells) < len(cells):
            found |= {c for c in spelled(cells, never) if lacks(c)}
    return found


def _is_hidden(
    path: Path | None, columns: Collection[str], options: dict, top: Iterable, never: set[str]
) -> bool:
    """Whether a file has a closed name somewhere that its columns, as they were read, do not have. The rule for every
    file: an assistant gets it only if the names it has can be told with certainty."""
    from . import look

    if spelled((a for a, b in (options.get("same") or {}).items() if not spelled([b], never)), never):
        return True
    known = {_alike(c) for c in columns}
    inside, rows = _may_be_names(top), list(top)
    if path and any(options.get(k) is not None for k in _WAYS):
        token = by_place_.SEEN.set(None)  # these names are not those of the answer
        try:
            usual = look.names_inside(path, options.get("sheet"), bool(options.get("sql")))
        finally:
            by_place_.SEEN.reset(token)
        if usual is None and options.get("encoding"):  # then the rows above can be unreadable, too
            return True
        names, above = usual or ((), ())
        inside |= _may_be_names(above)
        rows += above
        if any(_alike(n) not in known for n in spelled(names, never)):
            return True
    return any(_alike(n) not in known for n in _same(inside, never)) or bool(
        _with_closed(rows, columns, never)
    )


# Settings with which the names can come from another place than usual.
_WAYS = ("header_row", "name_rows", "separator", "encoding", "sql", "quote", "escape", "comment")


def take_over(store: Store, table: str) -> list[str]:
    """An assistant can import a file again in another project. What a person said there about the same file holds here
    too: which columns are closed, and which ones say who a row is about. Returns what to tell."""
    meta = data.table_meta(store, table)
    source, columns = meta["source"], set(meta["types"])
    never: set[str] = set()
    roles: dict[str, str] = {}
    place = Path((store.table_entry(table).get("place") or {}).get("path") or "")
    for file in sorted([*store.path.parent.glob("*/project.toml"), store.path.parent / "project.toml"]):
        if file.parent.resolve() == store.path.resolve() or not file.is_file():
            continue
        with contextlib.suppress(
            PipelineError, OSError, KeyError, ValueError
        ):  # a project that cannot be read
            other = Store(file.parent)
            for name, entry in other.manifest()["tables"].items():
                was = data.table_meta(other, name)
                same = was["source"].get("sha256") == source.get("sha256") or place.is_relative_to(
                    file.parent
                )
                if not (
                    same or was["source"].get("name") == source.get("name") or set(was["types"]) == columns
                ):
                    continue
                shut, now = closed(other), names_after(entry["steps"], was["types"])
                for column in columns:
                    called = now.get(column, column)
                    if spelled((column, called), shut):
                        never.add(column)
                    if (role := entry["roles"].get(called)) in WHO:
                        roles.setdefault(column, role)
    now = data.names_now(store, table)
    never = {now.get(c, c) for c in never} | never
    roles = {now.get(c, c): r for c, r in roles.items()}
    kept, before = store.table_entry(table)["roles"], closed(store)
    roles, never = {c: r for c, r in roles.items() if c not in kept}, never - before
    if not (roles or never):
        return []

    def change(manifest: dict) -> None:
        manifest["tables"][table]["roles"] = {**roles, **manifest["tables"][table]["roles"]}
        if never:
            section = manifest.setdefault("assistants", {})
            section["never"] = list(dict.fromkeys([*(section.get("never") or []), *sorted(never)]))

    store.update(change)
    store.audit("choices of another project taken over", table=table, roles=roles, never=sorted(never))
    said = (
        ["Which columns say who a row is about came along from another project with this file."]
        if roles
        else []
    )
    return said + (["Columns that are closed there are closed here too."] if never else [])


def is_unsure(store: Store, table: str) -> bool:
    """Whether nobody can tell how many people are behind this table, and no person allowed its numbers."""
    if data.table_meta(store, table)["id"] in allowed(store):
        return False
    return _is_marked(store, table) or is_waiting(store, table)


def _is_lost(store: Store, table: str, seen: tuple[str, ...] = ()) -> bool:
    return data.table_meta(store, table)["id"] not in allowed(store) and _is_marked(store, table, seen)


def _is_marked(store: Store, table: str, seen: tuple[str, ...] = ()) -> bool:
    """Whether a table was marked when it was made, or lost its people by what is known about them today: somebody can
    say later who the rows of a table are about that another one was made from."""
    meta, tables = data.table_meta(store, table), store.manifest()["tables"]
    if meta["source"].get("unsure"):
        return True
    seen = (*seen, table)  # a copy can have the name of the table that it was once copied from
    before = [t for t in behind(meta) if t in tables and t not in seen]
    return any(_is_lost(store, t, seen) for t in before) or _lost(store, table, meta)


def allowed(store: Store) -> list[str]:
    """The tables, by their exact rows, whose numbers a person allowed."""
    return (store.manifest().get("assistants") or {}).get("tables") or []


def unsure(store: Store) -> list[str]:
    """All tables that do not show how many people are behind them, also those that a person allowed."""
    return [t for t in store.manifest()["tables"] if _is_marked(store, t)]


def _lost(store: Store, name: str, meta: dict) -> bool:
    """Whether the columns are gone that name people, or seem to, in a table that this one was made from. An average of
    each ward then hides that a ward has one patient."""
    options, tables = meta["options"], store.manifest()["tables"]
    combine, reshape = options.get("combine"), options.get("reshape")
    before = [t for t in behind(meta) if t in tables and t != name]
    if not (combine or reshape or options.get("sql")):
        return False
    names = {t: found for t in before if (found := lone(store, t))}
    if not (combine or reshape):
        # Nobody can tell what a query did, only whether a column of that name is left.
        new = data.names_now(store, name).values() if name in tables else ()
        left = {c.lower() for c in (*meta["columns"], *new)}
        return any(not {c.lower() for c in found} & left for found in names.values())
    kept = {tuple(f) for m in (meta["source"].get("made") or {}).values() if not m["how"] for f in m["from"]}
    now = {t: data.names_now(store, t) for t in names}
    kept |= {(t, now[t].get(c, c)) for t, c in kept if t in now}  # a column can have a new name since
    counted = {t for t, found in names.items() if any((t, c) in kept for c in found)}
    for matched, on in _links(combine or {}):
        counted |= {t for t in matched if t in names and any(b in names[t] for _, b in on)}
    return bool(names.keys() - counted)


def loses_people(store: Store, name: str, meta: dict) -> bool:
    """Asked once, when a table is made."""
    tables = store.manifest()["tables"]
    before = [t for t in behind(meta) if t in tables]
    if any(_is_lost(store, t) for t in before):
        return True
    options = meta["options"]
    combine, reshape = options.get("combine"), options.get("reshape")
    was = data.table_meta(store, name) if name in tables else {"source": {}}
    if was["source"].get("unsure") and options.get("sql") and was["options"].get("sql") == options["sql"]:
        return True  # the same query on newer rows
    if _lost(store, name, meta):
        return True
    if not ACTOR.get():
        return False
    if not (combine or reshape):
        return bool(options.get("sql"))
    if any(who(store, t) for t in before):
        return False
    if combine and combine.get("how") == "groups":
        return True  # a row can stand for one person, and nothing left says so
    # Nobody said which column names the people, so rows count. They must not become more than there were, and one row
    # must not be spread over many: by a match on a column that a formula made, or from a table filtered down to it.
    for matched, on in _links(combine or {}):
        for t in filter(None, matched):
            if t not in tables:
                continue
            if any(b in data.derived_columns(store, t) for _, b in on):
                return True
            log = data.step_log(store, t)
            if log and log[-1]["after"] < FEW <= log[0]["before"]:
                return True
    if combine and combine.get("how") == "rows":
        files = [f for t in before for f in data.origins(data.table_meta(store, t))]
        return len(set(files)) < len(files) or len(combine["tables"]) > len(before)
    first = combine["base"] if combine else before[0]
    return meta["rows"] > data.table_meta(store, first)["rows"]


def of_finding(store: Store, finding: dict) -> bool:
    """Whether a result of the report rests on such a table."""
    tables = store.manifest()["tables"]
    return any(t in tables and is_unsure(store, t) for t in finding.get("made") or {})
