"""Offline journal reference data, Zotero annotations and optional online lookups."""

from __future__ import annotations

import html
import json
import math
import re
import unicodedata
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, quote_plus, urlencode
from urllib.request import urlopen

from .literature_settings import LiteratureSettings, validate_key


_SCRIPTS = {
    "sub": str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ"),
    "sup": str.maketrans("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ"),
}
_STYLE_TAG = re.compile(r"</?(?:i|em|b|strong|span)(?:(?:\s+[^<>]*)?/?>|\s*$)", re.I)
_SCRIPT_PAIR = re.compile(r"<(sub|sup)(?:\s+[^<>]*)?>([^<>]*)</\1\s*>", re.I)
_SCRIPT_TAG = re.compile(r"</?(?:sub|sup)(?:(?:\s+[^<>]*)?/?>|\s*$)", re.I)


def clean_scientific_markup(text: str, *, use_unicode_scripts: bool = True) -> str:
    """Render Zotero title markup as plain text without stripping unrelated angle brackets."""
    def script(match: re.Match) -> str:
        table = _SCRIPTS[match[1].lower()]
        content = match[2]
        if all(ord(char) in table for char in content):
            return content.translate(table)
        return content

    text = html.unescape(text or "")
    if "<" in text:
        text = _STYLE_TAG.sub("", text)
        if use_unicode_scripts:
            text = _SCRIPT_PAIR.sub(script, text)
        text, unmatched = _SCRIPT_TAG.subn("", text)
        if unmatched:
            # Some translated titles end in a truncated closing tag, e.g. <sub>CO2<.
            text = re.sub(r"</?\s*$", "", text)
    return " ".join(text.split())


def normalize_journal_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", name or "").casefold().replace("&", " and ")
    text = re.sub(r"['’\.]", "", text)
    return re.sub(r"[\W_]+", " ", text).strip().removeprefix("the ")


# Static reference, not a live JCR feed. CAS 2025 broad categories and reported
# IF/quartiles (including last available values for discontinued coverage):
# https://www.minicod.com/zh/journal-lists/cas/ (2026-11 snapshot).
# Keep one public record per title; aliases never inflate the journal count.
BUILTIN_JOURNALS: dict[str, dict[str, str]] = {}
_NAMES: dict[str, str] = {}
METRIC_FIELDS = ("impact_factor", "jcr_quartile", "cas_partition")


def _register(partition: str, rows: list[tuple[str, ...]], quartile: str = "SCI Q1"):
    for title, factor, *aliases in rows:
        BUILTIN_JOURNALS[title] = {
            "impact_factor": factor, "jcr_quartile": quartile, "cas_partition": f"中科院 {partition}",
        }
        for name in (title, *aliases):
            _NAMES[normalize_journal_name(name)] = title


_register("综合性期刊1区 Top", [
    ("Nature", "56.1"),
    ("Science", "47.3"),
    ("Proceedings of the National Academy of Sciences of the United States of America", "9.5",
     "PNAS", "PNAS USA", "Proc Natl Acad Sci USA", "Proc Natl Acad Sci U S A",
     "Proceedings of the National Academy of Sciences"),
    ("Nature Communications", "18.1", "Nat Commun", "Nat Comm", "Nature Communication"),
    ("Science Advances", "13.9", "Sci Adv"),
    ("Science Bulletin", "20.7", "Sci Bull"),
    ("National Science Review", "18.1", "NSR"),
    ("The Innovation", "39.5"),
    ("Advanced Science", "14.1", "Adv Sci"),
    ("Nature Reviews Methods Primers", "54.2"),
    ("Journal of Advanced Research", "17.1", "J Adv Res", "JAR"),
])
_register("综合性期刊2区", [
    ("Scientific Data", "7.2", "Sci Data"),
    ("iScience", "4.5"),
    ("Cell Reports Physical Science", "6.9"),
])
_register("综合性期刊3区", [
    ("Scientific Reports", "4.9", "Sci Rep"),
    ("PNAS Nexus", "4.8"),
    ("IEEE Sensors Journal", "4.5"),
])
_register("综合性期刊3区", [("Sensors", "4.0")], "SCI Q2")
_register("生物学1区 Top", [
    ("Cell", "45.1"),
    ("Nature Biotechnology", "44.5", "Nat Biotechnol"),
    ("Nature Genetics", "25.5", "Nat Genet"),
    ("Nature Methods", "28.3", "Nat Methods"),
    ("Nature Microbiology", "18.7", "Nat Microbiol"),
    ("Nature Reviews Microbiology", "104.6"),
    ("Nature Reviews Molecular Cell Biology", "118.0"),
    ("Nature Reviews Genetics", "51.4"),
    ("Nature Cell Biology", "22.7"),
    ("Cell Metabolism", "37.0"),
    ("Cell Research", "31.1"),
    ("Molecular Plant", "32.7"),
    ("Trends in Plant Science", "21.2"),
    ("Trends in Microbiology", "18.7"),
    ("Annual Review of Plant Biology", "26.4"),
    ("Annual Review of Biochemistry", "24.9"),
    ("Fungal Diversity", "27.0"),
    ("iMeta", "44.4"),
])
_register("环境科学与生态学1区 Top", [
    ("Environmental Science & Technology", "12.2", "EST", "ES&T", "Environ Sci Technol"),
    ("Water Research", "12.8", "WR", "Water Res"),
    ("Global Change Biology", "12.5", "GCB", "Glob Change Biol", "Glob Chang Biol"),
    ("Journal of Hazardous Materials", "10.6", "JHM", "J Hazard Mater"),
    ("Bioresource Technology", "8.2", "BITE", "Bioresour Technol"),
    ("Journal of Cleaner Production", "10.7", "JCP", "J Clean Prod"),
    ("Ecological Indicators", "8.7", "Ecol Indic"),
    ("Nature Sustainability", "32.1", "Nat Sustain"),
    ("Environment International", "10.2", "Environ Int"),
    ("One Earth", "15.5"),
    ("Biochar", "15.1"),
    ("Environmental Science and Ecotechnology", "14.3"),
    ("Critical Reviews in Environmental Science and Technology", "12.5"),
    ("Landscape and Urban Planning", "11.4"),
    ("Environmental Health Perspectives", "10.9", "EHP"),
    ("Resources, Conservation and Recycling", "10.4", "RCR", "Resour Conserv Recycl"),
    ("The ISME Journal", "10.2", "ISME J"),
    ("Global Environmental Change", "9.3"),
    ("Sustainable Production and Consumption", "9.2"),
    ("Ecology Letters", "7.7", "Ecol Lett"),
    ("Global Ecology and Biogeography", "6.5", "GEB"),
    ("Annual Review of Environment and Resources", "16.3"),
    ("Current Opinion in Environmental Sustainability", "8.6"),
])
_register("环境科学与生态学2区 Top", [
    ("Journal of Environmental Management", "9.2", "J Environ Manage", "J Environ Manag", "JEM"),
    ("Science of the Total Environment", "8.0", "STOTEN", "Sci Total Environ"),
    ("Chemosphere", "8.1"),
    ("Waste Management", "7.3", "Waste Manag", "WM"),
    ("Process Safety and Environmental Protection", "7.9"),
    ("Ecological Applications", "4.6"),
    ("Ecology", "4.1"),
])
_register("环境科学与生态学2区", [
    ("Environmental Research", "8.2", "Environ Res"),
    ("Environmental Science & Technology Letters", "7.3", "ES&T Lett", "Environ Sci Technol Lett"),
    ("Environmental Pollution", "7.2", "Environ Pollut"),
    ("Environmental Research Letters", "5.4", "ERL"),
    ("Environmental Modelling & Software", "5.2"),
    ("Climatic Change", "5.2"),
    ("Biogeochemistry", "4.3"),
    ("Water Research X", "7.0"),
    ("Water Resources Management", "5.7"),
    ("Ecotoxicology and Environmental Safety", "6.6"),
    ("Journal of Environmental Sciences", "6.5"),
    ("Ecological Engineering", "4.1"),
    ("Ecological Informatics", "8.5"),
    ("Ecological Monographs", "9.0"),
    ("Ecosystem Services", "7.8"),
    ("Landscape Ecology", "4.7"),
    ("Carbon Balance and Management", "7.0"),
    ("Environmental Microbiome", "6.2"),
    ("Environmental Technology & Innovation", "7.3"),
    ("Remote Sensing in Ecology and Conservation", "5.2"),
])
_register("环境科学与生态学2区", [
    ("Environmental Science & Policy", "5.5"),
    ("Sustainability Science", "5.3"),
    ("Advances in Water Resources", "4.1"),
], "SCI Q2")
_register("环境科学与生态学3区", [
    ("Journal of Geophysical Research: Biogeosciences", "3.7", "JGR", "JGR: Biogeosciences",
     "JGR Biogeosci", "J Geophys Res Biogeosci", "JGR G"),
], "SCI Q2")
_register("环境科学与生态学4区", [("Waste Management & Research", "4.2", "Waste Manag Res")], "SCI Q2")
# Last available CAS classification for this title is the 2022 edition.
_register("农林科学4区", [("Compost Science & Utilization", "1.2", "Compost Sci Util")], "SCI Q4")
_register("农林科学1区 Top", [
    ("Soil Biology and Biochemistry", "12.2", "SBB", "Soil Biol Biochem"),
    ("Geoderma", "7.9"),
    ("Catena", "6.6"),
    ("Agricultural and Forest Meteorology", "6.6", "AFM", "Agric For Meteorol"),
    ("Soil and Tillage Research", "8.4", "Soil Tillage Res"),
    ("Agriculture, Ecosystems & Environment", "7.7", "AGEE", "Agric Ecosyst Environ"),
    ("Agricultural Water Management", "7.8", "Agric Water Manag"),
    ("Agricultural Systems", "6.2"),
    ("Field Crops Research", "7.9"),
    ("Agronomy for Sustainable Development", "8.2"),
    ("International Soil and Water Conservation Research", "8.3"),
    ("European Journal of Agronomy", "6.7"),
    ("Computers and Electronics in Agriculture", "10.3"),
    ("Plant Phenomics", "8.2"),
    ("Food Chemistry", "10.4", "Food Chem"),
    ("Journal of Agricultural and Food Chemistry", "6.7", "JAFC", "J Agric Food Chem"),
    ("Horticulture Research", "9.5"),
    ("Forest Ecosystems", "5.4"),
    ("Industrial Crops and Products", "6.4"),
    ("Journal of Integrative Agriculture", "5.7"),
])
_register("地球科学1区 Top", [
    ("Nature Climate Change", "26.9", "Nat Clim Chang", "Nat Clim Change"),
    ("Nature Geoscience", "20.6", "Nat Geosci"),
    ("Nature Reviews Earth & Environment", "74.1"),
    ("Reviews of Geophysics", "38.5"),
    ("Earth-Science Reviews", "11.3", "ESR", "Earth Sci Rev"),
    ("Earth System Science Data", "13.6", "ESSD"),
    ("Global Biogeochemical Cycles", "6.9", "GBC", "Global Biogeochem Cycles"),
    ("Remote Sensing of Environment", "12.3", "RSE", "Remote Sens Environ"),
    ("IEEE Transactions on Geoscience and Remote Sensing", "9.4", "TGRS", "IEEE TGRS",
     "IEEE Trans Geosci Remote Sens"),
    ("IEEE Geoscience and Remote Sensing Magazine", "13.7", "GRSM"),
    ("ISPRS Journal of Photogrammetry and Remote Sensing", "12.9", "ISPRS J Photogramm Remote Sens"),
    ("International Journal of Applied Earth Observation and Geoinformation", "8.2", "JAG", "IJAEOG"),
    ("Journal of Remote Sensing", "11.0"),
    ("GIScience & Remote Sensing", "6.8"),
    ("International Journal of Geographical Information Science", "5.9", "IJGIS"),
    ("Earth's Future", "8.5"),
    ("Communications Earth & Environment", "9.3"),
    ("Journal of Hydrology", "7.3", "J Hydrol"),
    ("Hydrology and Earth System Sciences", "7.0", "HESS"),
    ("Atmospheric Chemistry and Physics", "5.7", "ACP"),
    ("Geochimica et Cosmochimica Acta", "5.2", "GCA"),
    ("Earth and Planetary Science Letters", "4.8", "EPSL"),
    ("Global and Planetary Change", "4.7"),
    ("Geology", "4.6"),
    ("Weather and Climate Extremes", "7.2"),
    ("npj Climate and Atmospheric Science", "9.6"),
    ("AGU Advances", "7.4"),
    ("Advances in Climate Change Research", "5.6"),
])
_register("地球科学2区 Top", [
    ("Geophysical Research Letters", "5.0", "GRL", "Geophys Res Lett"),
    ("Water Resources Research", "6.3", "WRR"),
    ("Bulletin of the American Meteorological Society", "6.9", "BAMS"),
    ("Journal of Geophysical Research: Solid Earth", "4.0", "JGR Solid Earth"),
])
_register("地球科学2区 Top", [("Journal of Climate", "4.3", "J Clim")], "SCI Q2")
_register("地球科学2区", [
    ("Biogeosciences", "4.5", "BG"),
    ("The Cryosphere", "4.9", "TC"),
    ("Journal of Geophysical Research: Earth Surface", "4.1", "JGR Earth Surface"),
    ("Geoscientific Model Development", "4.9", "GMD"),
    ("Earth System Dynamics", "6.3", "ESD"),
    ("Remote Sensing", "4.3", "Remote Sens"),
    ("IEEE Journal of Selected Topics in Applied Earth Observations and Remote Sensing", "6.3",
     "JSTARS", "IEEE JSTARS"),
    ("Marine Pollution Bulletin", "4.9"),
    ("Computers & Geosciences", "4.1"),
])
_register("地球科学2区", [
    ("Climate Dynamics", "4.0"),
    ("Climate of the Past", "3.8"),
    ("Atmospheric Research", "4.5"),
    ("Journal of Advances in Modeling Earth Systems", "4.6", "JAMES"),
], "SCI Q2")
_register("地球科学3区", [("Permafrost and Periglacial Processes", "4.2", "PPP", "Permafr Periglac Process")])
_register("计算机科学1区 Top", [
    ("IEEE Communications Surveys & Tutorials", "50.6", "COMST"),
    ("Foundations and Trends in Machine Learning", "36.6"),
    ("Proceedings of the IEEE", "30.9", "Proc IEEE"),
    ("ACM Computing Surveys", "30.4", "CSUR"),
    ("Nature Machine Intelligence", "29.8", "Nat Mach Intell"),
    ("Science Robotics", "25.5"),
    ("IEEE Transactions on Pattern Analysis and Machine Intelligence", "20.4", "TPAMI", "PAMI",
     "IEEE TPAMI", "IEEE Trans Pattern Anal Mach Intell"),
    ("Nature Computational Science", "20.3"),
    ("Artificial Intelligence Review", "18.8"),
    ("Information Fusion", "17.4"),
    ("IEEE Journal on Selected Areas in Communications", "16.8", "JSAC"),
    ("IEEE Transactions on Evolutionary Computation", "15.9", "TEVC"),
    ("IEEE Transactions on Image Processing", "15.3", "TIP", "IEEE TIP", "IEEE Trans Image Process"),
    ("ACM Transactions on Graphics", "13.0", "TOG", "ACM TOG"),
    ("IEEE Transactions on Knowledge and Data Engineering", "11.6", "TKDE"),
    ("IEEE Transactions on Cybernetics", "11.3", "TCYB"),
    ("IEEE Transactions on Robotics", "11.1", "TRO"),
    ("IEEE Transactions on Circuits and Systems for Video Technology", "10.8", "TCSVT"),
    ("IEEE Transactions on Multimedia", "9.9", "TMM"),
    ("IEEE Transactions on Neural Networks and Learning Systems", "9.7", "TNNLS"),
    ("ACM Transactions on Computer-Human Interaction", "9.6", "TOCHI"),
    ("Expert Systems with Applications", "9.4", "ESWA"),
    ("Pattern Recognition", "9.1", "PR"),
    ("Engineering Applications of Artificial Intelligence", "9.0", "EAAI"),
    ("IEEE Transactions on Information Forensics and Security", "8.7", "TIFS"),
    ("Information Processing & Management", "8.1"),
    ("Knowledge-Based Systems", "8.0", "KBS"),
    ("ACM Transactions on Software Engineering and Methodology", "6.9", "TOSEM"),
    ("IEEE Transactions on Software Engineering", "6.0", "TSE"),
])
_register("计算机科学2区", [
    ("Journal of Statistical Software", "14.3"),
    ("Computational Linguistics", "13.4"),
    ("Transactions of the Association for Computational Linguistics", "11.7", "TACL"),
    ("ACM Transactions on Information Systems", "11.2", "TOIS"),
    ("International Journal of Computer Vision", "10.3", "IJCV"),
    ("Neurocomputing", "6.7"),
    ("Automatica", "6.2"),
])
_register("计算机科学2区 Top", [
    ("Neural Networks", "7.2"),
    ("IEEE Transactions on Visualization and Computer Graphics", "6.8", "TVCG"),
])
_register("计算机科学4区", [("Journal of Machine Learning Research", "6.8", "JMLR")])
_register("化学1区 Top", [
    ("Chemical Reviews", "64.2", "Chem Rev"),
    ("Nature Reviews Chemistry", "50.3"),
    ("Nature Catalysis", "48.3"),
    ("Chemical Society Reviews", "48.3", "Chem Soc Rev"),
    ("Nature Chemistry", "24.5", "Nat Chem"),
    ("Applied Catalysis B: Environment and Energy", "19.7", "Applied Catalysis B: Environmental"),
    ("Accounts of Chemical Research", "18.0", "Acc Chem Res"),
    ("Angewandte Chemie International Edition", "17.6", "Angew Chem Int Ed"),
    ("Journal of the American Chemical Society", "16.6", "JACS", "J Am Chem Soc"),
    ("ACS Catalysis", "13.6"),
    ("Green Chemistry", "10.6"),
    ("Chemical Science", "8.1"),
    ("Analytical Chemistry", "7.3"),
])
_register("材料科学1区 Top", [
    ("Nature Reviews Materials", "83.3"),
    ("Nature Energy", "70.1"),
    ("Progress in Materials Science", "42.9"),
    ("Nano-Micro Letters", "38.5"),
    ("Nature Materials", "38.0", "Nat Mater"),
    ("Nature Nanotechnology", "37.5", "Nat Nanotechnol"),
    ("Joule", "37.1"),
    ("Energy & Environmental Science", "30.5", "EES"),
    ("Advanced Materials", "29.1", "Adv Mater"),
    ("Advanced Energy Materials", "25.5", "Adv Energy Mater"),
    ("Materials Today", "24.1"),
])
_register("医学1区 Top", [
    ("CA: A Cancer Journal for Clinicians", "685.2"),
    ("The Lancet", "109.0"),
    ("Nature Reviews Clinical Oncology", "94.6"),
    ("Nature Reviews Drug Discovery", "91.2"),
    ("New England Journal of Medicine", "84.5", "NEJM", "N Engl J Med"),
    ("Signal Transduction and Targeted Therapy", "81.2"),
    ("Annals of Oncology", "80.4"),
    ("JAMA", "65.4", "Journal of the American Medical Association"),
    ("Nature Reviews Cancer", "60.7"),
])
_register("工程技术1区 Top", [
    ("Nature Electronics", "42.3"),
    ("Progress in Energy and Combustion Science", "41.3"),
    ("Annual Review of Fluid Mechanics", "26.1"),
    ("Advances in Applied Energy", "18.3"),
    ("Renewable and Sustainable Energy Reviews", "18.0", "RSER"),
    ("Journal of Manufacturing Systems", "14.9"),
    ("Cement and Concrete Composites", "14.4"),
    ("Applied Energy", "12.2", "Appl Energy"),
    ("Energy Conversion and Management", "11.8"),
    ("Additive Manufacturing", "11.3"),
])
_register("工程技术2区", [("Cold Regions Science and Technology", "4.9", "CRST", "Cold Reg Sci Technol")])

# Supplemental offline estimates for food science, microbiology and bioinformatics.
_register("农林科学1区 Top", [
    ("Food Research International", "8.1", "Food Res Int", "FRI"),
    ("Trends in Food Science & Technology", "15.1", "Trends Food Sci Technol", "TIFS&T"),
    ("Nature Food", "23.6", "Nat Food"),
    ("Food Hydrocolloids", "11.0", "Food Hydrocoll"),
    ("Critical Reviews in Food Science and Nutrition", "7.3", "Crit Rev Food Sci Nutr"),
    ("LWT - Food Science and Technology", "6.0", "LWT", "LWT Food Sci Technol"),
])
_register("生物学1区 Top", [
    ("mBio", "5.1"),
    ("Microbiome", "13.8"),
    ("Nucleic Acids Research", "16.6", "Nucleic Acids Res", "NAR"),
    ("npj Biofilms and Microbiomes", "7.8", "NPJ Biofilms Microbiomes"),
])
_register("生物学2区 Top", [("Frontiers in Microbiology", "4.0", "Front Microbiol")], "SCI Q2")
_register("生物学2区", [
    ("mSystems", "5.0"),
    ("Synthetic and Systems Biotechnology", "4.4", "Synth Syst Biotechnol", "SSB"),
    ("Bioinformatics", "4.4"),
    ("Briefings in Bioinformatics", "6.8", "Brief Bioinform", "BIB"),
    ("PLOS Computational Biology", "3.8", "PLoS Comput Biol"),
])
_register("生物学2区", [
    ("ACS Synthetic Biology", "3.7", "ACS Synth Biol"),
    ("Computational and Structural Biotechnology Journal", "4.4", "Comput Struct Biotechnol J", "CSBJ"),
    ("Applied and Environmental Microbiology", "3.9", "Appl Environ Microbiol", "AEM"),
    ("Environmental Microbiology", "4.3", "Environ Microbiol"),
], "SCI Q2")
_register("生物学3区", [
    ("Microorganisms", "4.1"),
    ("mSphere", "3.7"),
    ("FEMS Microbiology Ecology", "3.5", "FEMS Microbiol Ecol"),
    ("Journal of Applied Microbiology", "3.2", "J Appl Microbiol"),
], "SCI Q2")
_register("生物学4区", [("Current Genomics", "2.0", "Curr Genomics")], "SCI Q3")
_register("工程技术1区 Top", [("Metabolic Engineering", "6.8", "Metab Eng")])


_CAS = re.compile(
    r"(?:(?P<label>中科院|新锐)(?P<category>[^0-9\n;|]{0,40})(?P<zone>[1-4])\s*区"
    r"|(?<!\w)CAS[ :=]*Q[ \t]*(?P<q>[1-4])\b)(?:[ \t]*\(?[ \t]*(?P<top>Top)\b\)?)?", re.I,
)
_CORRESPONDING = re.compile(r"[*＊]|[(（]?\s*(?:corresponding(?: author)?|通讯(?:作者)?)\s*[)）]?", re.I)


def parse_metrics_from_text(extra: str = "", tags: list[str] | None = None) -> dict:
    text = "\n".join([extra or "", *(tags or [])])
    result = dict.fromkeys((*METRIC_FIELDS, "title_zh", "corresponding_author"), "")
    for field, label in (
        ("title_zh", r"title[-_ ]?translation|translated[-_ ]?title|中文标题|标题翻译"),
        ("corresponding_author", r"corresponding[-_ ]?author|通讯作者"),
    ):
        match = re.search(rf"(?:{label})[ \t]*[:=：＝][ \t]*(?:\r?\n)?([^\r\n]+)", text, re.I)
        if match:
            result[field] = match[1].strip()
            text = text[:match.start()] + text[match.end():]
    text = unicodedata.normalize("NFKC", text)
    factor = re.search(r"(?:(?<![a-z0-9])(?:IF|impact[ _-]?factor)|影响因子)[ \t:=]*(\d+(?:\.\d+)?)", text, re.I)
    if factor:
        result["impact_factor"] = factor[1]
    cas = _CAS.search(text)
    if cas:
        category = re.sub(r"\s+", " ", (cas["category"] or "").strip(" :=\t"))
        zone = cas["zone"] or cas["q"]
        label = cas["label"] or "中科院"
        result["cas_partition"] = f"{label} {category}{zone}区" + (" Top" if cas["top"] else "")
    # A CAS Q1 label does not imply a JCR quartile.
    text = _CAS.sub(" ", text)
    quartile = re.search(r"(?<![a-z0-9])(?:(SSCI|ESCI|AHCI|SCIE?|JCR)[ :=-]*)?Q[ \t]*([1-4])\b", text, re.I)
    if quartile:
        prefix = (quartile[1] or "SCI").upper().replace("SCIE", "SCI")
        result["jcr_quartile"] = f"{prefix} Q{quartile[2]}"
    return result


class EasyScholarError(ValueError):
    """Only fixed messages may cross the boundary of the key-bearing request."""


def _easyscholar_error(code, message=""):
    if code == 429 or re.search(r"额度|次数|上限|频繁|限流|quota|limit", message, re.I):
        return EasyScholarError("EasyScholar 查询额度不足或请求过于频繁，请稍后重试。")
    if code in (401, 403) or re.search(r"密钥|密匙|认证|授权|key|token", message, re.I):
        return EasyScholarError("EasyScholar 密钥无效或未获授权，请检查 SecretKey。")
    return EasyScholarError("EasyScholar 接口返回错误，请检查密钥和服务状态后重试。")


def _rank_fields(official, secret_key):
    fields = {}
    secrets = (secret_key, quote(secret_key, safe=""), quote_plus(secret_key))
    for group in ("all", "select"):
        entries = official.get(group)
        if isinstance(entries, dict):
            entries = ({"code": code, "rank": value} for code, value in entries.items())
        elif not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            code = re.sub(r"[\s_&-]", "", str(entry.get("code") or "").casefold())
            name = str(entry.get("name") or "").casefold()
            value = entry.get("rank", entry.get("value"))
            if not isinstance(value, (str, int, float)) or value is False:
                continue
            value = str(value).strip()
            if not value or any(secret in value for secret in secrets):
                continue
            if code in ("if", "jif", "impactfactor", "if5") or re.search(r"影响因子|impact\s*factor|\bj?if\b", name):
                five_year = code.endswith("5") or re.search(r"(?:5|五)\s*(?:年|[- ]?year)", name)
                code = "sciif5" if five_year else "sciif"
            elif "中科院" in name and code not in ("sciup", "sciuptop", "scibase"):
                code = "cas"
            elif "新锐" in name and "top" not in code:
                code = "xr"
            elif code not in ("sci", "scie", "ssci", "ahci", "esci", "jcr"):
                index = re.search(r"ssci|ahci|esci|scie?|jcr", name.replace("&", ""))
                if index:
                    code = index[0]
            if code:
                fields.setdefault(code, []).append(unicodedata.normalize("NFKC", value))
    return fields


def _rank_values(fields, codes):
    for code in codes:
        for value in fields.get(code, ()):
            yield code, value


def _rank_partition(fields, label, codes, top_codes):
    for _, text in _rank_values(fields, codes):
        zone = re.search(r"(?<!\d)([1-4])\s*区", text)
        if not zone:
            continue
        category = re.sub(r"中科院|新锐(?:学术)?|分区|大类|升级版|基础版|20\d\d年?|Top|CAS", "",
                          text[:zone.start()], flags=re.I).strip(" :()[]-")
        top = "top" in text.casefold() or any(fields.get(k) for k in top_codes)
        return f"{label} {category}{zone[1]}区" + (" Top" if top else "")
    return ""


def query_easyscholar(journal: str, secret_key: str, *, timeout: int = 10, opener=None) -> dict:
    secret_key = validate_key(secret_key)
    if not secret_key:
        raise EasyScholarError("请先填写 EasyScholar SecretKey。")
    try:
        params = urlencode({"secretKey": secret_key, "publicationName": journal.strip()})
        url = "https://www.easyscholar.cc/open/getPublicationRank?" + params
        with (opener or urlopen)(url, timeout=timeout) as response:
            payload = json.load(response)
    except HTTPError as error:
        raise _easyscholar_error(error.code) from None
    except TimeoutError:
        raise EasyScholarError("EasyScholar 连接超时，请稍后重试。") from None
    except (ValueError, TypeError):
        raise EasyScholarError("EasyScholar 返回的数据格式无效。") from None
    except Exception:
        raise EasyScholarError("无法连接 EasyScholar，请检查网络后重试。") from None
    if not isinstance(payload, dict):
        raise EasyScholarError("EasyScholar 返回的数据格式无效。")
    if payload.get("code") != 200:
        raise _easyscholar_error(payload.get("code"), str(payload.get("msg") or payload.get("message") or ""))
    data = payload.get("data")
    official = data.get("officialRank") if isinstance(data, dict) else None
    fields = _rank_fields(official, secret_key) if isinstance(official, dict) else {}
    factor = quartile = ""
    for _, value in _rank_values(fields, ("sciif", "sciif5")):
        if match := re.search(r"\d+(?:\.\d+)?", value):
            factor = match[0]
            break
    for code, value in _rank_values(fields, ("sci", "scie", "ssci", "ahci", "esci", "jcr")):
        if match := re.search(r"(?:(SSCI|AHCI|ESCI|SCIE?)\s*)?Q\s*([1-4])(?!\d)", value, re.I):
            index = (match[1] or code).upper()
            quartile = f"{'SCI' if index in ('SCIE', 'JCR') else index} Q{match[2]}"
            break
    cas = _rank_partition(fields, "中科院", ("sciup", "scibase", "cas"), ("sciuptop", "castop"))
    xr = _rank_partition(fields, "新锐", ("xr", "xinrui", "xinruixueshu"), ("xrtop", "xinruitop", "xinruixueshutop"))
    return {"impact_factor": factor, "jcr_quartile": quartile, "cas_2025": cas, "xr_2026": xr,
            "cas_partition": cas or xr, "source": "easyscholar"}


def _openalex_factor(journal: str, issn: str, timeout: int) -> str:
    number = re.search(r"\b(\d{4})-?(\d{3}[\dX])\b", (issn or "").upper())
    if not number and not journal:
        return ""
    params = {"filter": f"issn:{number[1]}-{number[2]}"} if number else {"search": journal}
    try:
        with urlopen("https://api.openalex.org/sources?" + urlencode(params), timeout=timeout) as response:
            data = json.load(response)
        for row in data.get("results", []):
            if not number and row.get("display_name") and (
                normalize_journal_name(row["display_name"]) != normalize_journal_name(journal)
            ):
                continue
            value = (row.get("summary_stats") or {}).get("2yr_mean_citedness")
            if value is not None:
                factor = float(value)
                if math.isfinite(factor) and factor >= 0:
                    return f"{factor:.1f}"
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, OverflowError):
        pass
    return ""


def lookup_journal_metrics(journal: str, *, issn: str = "", extra: str = "", tags: list[str] | None = None,
                           allow_online: bool = False, custom_overrides: dict | None = None,
                           timeout: int = 8, data_root: Path | None = None,
                           partition_scheme: str | None = None, prefer_local_db: bool = False,
                           easyscholar_key: str = "", allow_easyscholar: bool = False,
                           easyscholar_opener=None) -> dict:
    """Fill fields independently. Source identifies the IF provider, or the first available label."""
    from .journal_metrics_db import (
        cache_online_journal, default_data_root, get_partition_scheme, has_xr_partitions, lookup_local_journal,
    )

    local = lookup_local_journal(journal, issn=issn, scheme=partition_scheme, data_root=data_root,
                                 refresh_openalex=allow_online and not (allow_easyscholar or easyscholar_key)) or {}
    key = normalize_journal_name(journal)
    title = _NAMES.get(key, key)
    custom = {}
    for name, values in (custom_overrides or {}).items():
        normalized = normalize_journal_name(name)
        if _NAMES.get(normalized, normalized) == title or (issn and name == issn):
            custom = values
            break
    builtin = BUILTIN_JOURNALS.get(title, {})
    zotero = parse_metrics_from_text(extra, tags) if extra or tags else {}
    if not local.get("cas_partition") and (builtin or zotero) and has_xr_partitions(data_root, partition_scheme):
        builtin = {**builtin, "cas_partition": ""}
        if prefer_local_db and zotero.get("cas_partition", "").startswith("中科院"):
            zotero["cas_partition"] = ""
    sources = [("custom", custom), ("local_db", local), ("builtin", builtin)]
    sources.insert(len(sources) if prefer_local_db else 0, ("zotero", zotero))
    result = dict.fromkeys((*METRIC_FIELDS, "source"), "")

    def fill(source, values):
        for field in METRIC_FIELDS:
            value = str(values.get(field) or "").strip()
            if value and not result[field]:
                result[field] = value
                if not result["source"] or field == "impact_factor":
                    result["source"] = source

    def cache(source, **metrics):
        try:
            cache_online_journal(journal, issn=issn, source=source, data_root=data_root, **metrics)
        except Exception:
            pass  # A read-only or busy cache must not discard a successful lookup.

    for source, values in sources:
        fill(source, values)
    if (allow_easyscholar or allow_online) and key and not all(result[k] for k in METRIC_FIELDS):
        try:
            secret = validate_key(easyscholar_key)
            if not secret and allow_easyscholar:
                path = Path(data_root or default_data_root()) / "literature-settings.json"
                config = LiteratureSettings(path=path).effective_config()["easyscholar"]
                if config["auto_lookup"]:
                    secret = config["secret_key"]
            if secret:
                online = query_easyscholar(journal, secret, timeout=timeout, opener=easyscholar_opener)
                scheme = partition_scheme or local.get("partition_scheme") or get_partition_scheme(data_root)
                fill("easyscholar", {**online, "cas_partition": online[scheme]})
                fields = ("impact_factor", "jcr_quartile", "cas_2025", "xr_2026")
                if any(online[k] for k in fields):
                    cache("easyscholar", **{k: online[k] for k in fields})
        except Exception:
            pass  # Optional enrichment must not interrupt search or citation verification.
    if allow_online and not result["impact_factor"]:
        factor = _openalex_factor(journal, issn, timeout)
        if factor:
            result.update(impact_factor=factor, source="openalex")
            cache("openalex", impact_factor=factor)
    return result


def extract_author_roles(authors: list[str] | str | None, *, first_author: str = "",
                         corresponding_author: str = "", extra: str = "") -> dict:
    if isinstance(authors, str):
        authors = re.split(r"[,，;；\r\n]+", authors)
    if authors is not None and not isinstance(authors, list):
        raise ValueError("authors 必须为字符串或列表。")

    def clean(name: str) -> str:
        return _CORRESPONDING.sub("", name).strip(" \t\r\n†‡")

    names = []
    marked = ""
    for author in authors or []:
        if not isinstance(author, str):
            raise ValueError("作者姓名必须为字符串。")
        name = clean(author)
        if name:
            names.append(name)
            if not marked and _CORRESPONDING.search(author):
                marked = name
    corresponding = (corresponding_author or "").strip()
    if not corresponding and extra:
        corresponding = parse_metrics_from_text(extra)["corresponding_author"]
    return {
        "authors": names,
        "first_author": clean(first_author or "") or (names[0] if names else ""),
        "corresponding_author": clean(corresponding) or marked,
    }
