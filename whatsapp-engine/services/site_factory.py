"""AI website factory: generates a complete client preview site.

Output is a single self-contained HTML file per client (no build step, no
external assets), served at /previews/<slug>. That makes previews instant to
share on WhatsApp and trivial to host behind Caddy/Nginx.

Content is trilingual (English / Hindi / Marathi) with an in-page language
switcher and a 1-tap WhatsApp booking button.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field

COPY = {
    "en": {
        "nav_services": "Services",
        "nav_about": "About",
        "nav_contact": "Contact",
        "cta": "Book on WhatsApp",
        "hero_badge": "Now taking bookings",
        "services_title": "What we do",
        "about_title": "About us",
        "contact_title": "Visit or call us",
        "form_name": "Your name",
        "form_phone": "Phone number",
        "form_message": "What do you need?",
        "form_send": "Send on WhatsApp",
        "footer": "All rights reserved.",
        "hours": "Open Mon-Sat, 10am - 8pm",
    },
    "hi": {
        "nav_services": "सेवाएं",
        "nav_about": "हमारे बारे में",
        "nav_contact": "संपर्क",
        "cta": "WhatsApp पर बुक करें",
        "hero_badge": "बुकिंग शुरू",
        "services_title": "हम क्या करते हैं",
        "about_title": "हमारे बारे में",
        "contact_title": "मिलें या कॉल करें",
        "form_name": "आपका नाम",
        "form_phone": "फ़ोन नंबर",
        "form_message": "आपको क्या चाहिए?",
        "form_send": "WhatsApp पर भेजें",
        "footer": "सर्वाधिकार सुरक्षित।",
        "hours": "सोम-शनि, सुबह 10 - रात 8",
    },
    "mr": {
        "nav_services": "सेवा",
        "nav_about": "आमच्याबद्दल",
        "nav_contact": "संपर्क",
        "cta": "WhatsApp वर बुक करा",
        "hero_badge": "बुकिंग सुरू",
        "services_title": "आम्ही काय करतो",
        "about_title": "आमच्याबद्दल",
        "contact_title": "भेटा किंवा कॉल करा",
        "form_name": "तुमचे नाव",
        "form_phone": "फोन नंबर",
        "form_message": "तुम्हाला काय हवे आहे?",
        "form_send": "WhatsApp वर पाठवा",
        "footer": "सर्व हक्क राखीव.",
        "hours": "सोम-शनि, सकाळी 10 - रात्री 8",
    },
}

CATEGORY_COPY = {
    "interior_designer": {
        "tagline": {
            "en": "Interiors that feel like home",
            "hi": "घर जैसा महसूस होने वाला इंटीरियर",
            "mr": "घरासारखे वाटणारे इंटीरियर",
        },
        "services": [
            ("Modular Kitchens", "मॉड्यूलर किचन", "मॉड्युलर किचन"),
            ("Living Room Design", "लिविंग रूम डिज़ाइन", "लिव्हिंग रूम डिझाइन"),
            ("Wardrobes & Storage", "वार्डरोब और स्टोरेज", "वॉर्डरोब आणि स्टोरेज"),
            ("False Ceiling", "फॉल्स सीलिंग", "फॉल्स सीलिंग"),
        ],
    },
    "architect": {
        "tagline": {"en": "Design that stands the test of time", "hi": "समय की कसौटी पर खरा डिज़ाइन", "mr": "काळाच्या कसोटीवर उतरणारे डिझाइन"},
        "services": [
            ("Building Design", "बिल्डिंग डिज़ाइन", "इमारत डिझाइन"),
            ("3D Visualisation", "3D विज़ुअलाइज़ेशन", "3D व्हिज्युअलायझेशन"),
            ("Approvals & Drawings", "अप्रूवल और ड्रॉइंग", "मंजुरी आणि ड्रॉइंग"),
            ("Site Supervision", "साइट सुपरविज़न", "साइट देखरेख"),
        ],
    },
    "photographer": {
        "tagline": {"en": "Moments worth keeping", "hi": "याद रखने लायक पल", "mr": "लक्षात ठेवण्यासारखे क्षण"},
        "services": [
            ("Wedding Photography", "वेडिंग फोटोग्राफी", "वेडिंग फोटोग्राफी"),
            ("Pre-Wedding Shoots", "प्री-वेडिंग शूट", "प्री-वेडिंग शूट"),
            ("Product Photography", "प्रोडक्ट फोटोग्राफी", "प्रोडक्ट फोटोग्राफी"),
            ("Event Coverage", "इवेंट कवरेज", "इव्हेंट कव्हरेज"),
        ],
    },
    "boutique": {
        "tagline": {"en": "Style stitched for you", "hi": "आपके लिए सिला हुआ स्टाइल", "mr": "तुमच्यासाठी शिवलेली स्टाईल"},
        "services": [
            ("Bridal Wear", "ब्राइडल वियर", "ब्रायडल वेअर"),
            ("Custom Tailoring", "कस्टम टेलरिंग", "कस्टम टेलरिंग"),
            ("Designer Sarees", "डिज़ाइनर साड़ियाँ", "डिझायनर साड्या"),
            ("Alterations", "अल्टरेशन", "अल्टरेशन"),
        ],
    },
    "salon": {
        "tagline": {"en": "Look good, feel better", "hi": "अच्छा दिखें, बेहतर महसूस करें", "mr": "चांगले दिसा, छान वाटा"},
        "services": [
            ("Hair Styling", "हेयर स्टाइलिंग", "हेअर स्टायलिंग"),
            ("Bridal Makeup", "ब्राइडल मेकअप", "ब्रायडल मेकअप"),
            ("Skin Care", "स्किन केयर", "स्किन केअर"),
            ("Spa & Massage", "स्पा और मसाज", "स्पा आणि मसाज"),
        ],
    },
    "gym": {
        "tagline": {"en": "Stronger every single day", "hi": "हर दिन मज़बूत", "mr": "दररोज मजबूत"},
        "services": [
            ("Personal Training", "पर्सनल ट्रेनिंग", "पर्सनल ट्रेनिंग"),
            ("Weight Training", "वेट ट्रेनिंग", "वेट ट्रेनिंग"),
            ("Cardio Zone", "कार्डियो ज़ोन", "कार्डिओ झोन"),
            ("Diet Planning", "डाइट प्लानिंग", "डाएट प्लॅनिंग"),
        ],
    },
    "real_estate": {
        "tagline": {"en": "Find the right property", "hi": "सही प्रॉपर्टी खोजें", "mr": "योग्य मालमत्ता शोधा"},
        "services": [
            ("Buy & Sell", "खरीदें और बेचें", "खरेदी आणि विक्री"),
            ("Rentals", "किराया", "भाडे"),
            ("Site Visits", "साइट विज़िट", "साइट भेटी"),
            ("Legal Help", "लीगल सहायता", "कायदेशीर मदत"),
        ],
    },
    "restaurant": {
        "tagline": {"en": "Fresh food, warm welcome", "hi": "ताज़ा खाना, प्यारा स्वागत", "mr": "ताजे अन्न, मनापासून स्वागत"},
        "services": [
            ("Dine In", "डाइन इन", "डाइन इन"),
            ("Home Delivery", "होम डिलीवरी", "घरपोच डिलिव्हरी"),
            ("Party Orders", "पार्टी ऑर्डर", "पार्टी ऑर्डर"),
            ("Catering", "कैटरिंग", "केटरिंग"),
        ],
    },
}

DEFAULT_COPY = {
    "tagline": {"en": "Trusted by customers in your city", "hi": "आपके शहर के ग्राहकों का भरोसा", "mr": "तुमच्या शहरातील ग्राहकांचा विश्वास"},
    "services": [
        ("Consultation", "सलाह", "सल्ला"),
        ("Custom Work", "कस्टम काम", "कस्टम काम"),
        ("On-site Service", "ऑन-साइट सेवा", "ऑन-साइट सेवा"),
        ("After-sales Support", "बिक्री के बाद सहायता", "विक्रीनंतर मदत"),
    ],
}


@dataclass
class SiteSpec:
    business_name: str
    category: str = ""
    city: str = ""
    phone: str = ""
    whatsapp: str = ""
    email: str = ""
    address: str = ""
    instagram: str = ""
    tagline: str = ""
    services: list[tuple[str, str, str]] = field(default_factory=list)
    primary_language: str = "en"
    accent: str = "#0f766e"
    about: str = ""


def slugify(value: str, city: str = "") -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:60]
    if city:
        base = f"{base}-{re.sub(r'[^a-z0-9]+', '-', city.lower()).strip('-')[:20]}"
    return base or "client"


def spec_from_lead(lead, *, language: str | None = None) -> SiteSpec:
    """Build a spec from a CRM lead, filling gaps with category defaults."""
    category = (getattr(lead, "category", "") or "").lower().replace(" ", "_").replace("-", "_")
    copy = CATEGORY_COPY.get(category, DEFAULT_COPY)
    lang = (language or getattr(lead, "language", "en") or "en").lower()
    primary = "mr" if lang.startswith("mar") else ("hi" if lang.startswith("hin") else "en")
    if lang == "hinglish":
        primary = "hi"

    return SiteSpec(
        business_name=getattr(lead, "business_name", "Your Business"),
        category=category,
        city=getattr(lead, "city", ""),
        phone=getattr(lead, "phone", ""),
        whatsapp=getattr(lead, "whatsapp", "") or getattr(lead, "phone", ""),
        email=getattr(lead, "email", ""),
        address=getattr(lead, "address", ""),
        instagram=getattr(lead, "instagram", ""),
        tagline=copy["tagline"][primary],
        services=list(copy["services"]),
        primary_language=primary,
    )


def _e(value: str) -> str:
    return html.escape(str(value or ""), quote=True)


def _wa_number(number: str) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = f"91{digits}"
    return digits


def _tel(number: str) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit() or ch == "+")
    return digits


def render_site(spec: SiteSpec) -> str:
    """Return one self-contained HTML document for the client preview."""
    lang = spec.primary_language if spec.primary_language in COPY else "en"
    copy = COPY[lang]
    wa = _wa_number(spec.whatsapp or spec.phone)
    tel = _tel(spec.phone)
    business = _e(spec.business_name)
    city = _e(spec.city)

    services_html = "".join(
        f'<article class="card"><h3>{_e(name)}</h3>'
        f'<p>{_e(desc)}</p></article>'
        for name, desc in [
            (item[0], item[1]) if lang == "en" else (item[0], item[2])
            for item in spec.services
        ]
    )

    services_json = json.dumps(
        [
            {
                "en": item[0],
                "hi": item[1] if len(item) > 1 else item[0],
                "mr": item[2] if len(item) > 2 else item[0],
            }
            for item in spec.services
        ],
        ensure_ascii=False,
    )
    taglines_json = json.dumps(
        {
            "en": spec.tagline or DEFAULT_COPY["tagline"]["en"],
            "hi": spec.tagline or DEFAULT_COPY["tagline"]["hi"],
            "mr": spec.tagline or DEFAULT_COPY["tagline"]["mr"],
        },
        ensure_ascii=False,
    )

    about = spec.about or (
        f"{spec.business_name} serves customers in {spec.city or 'the city'} "
        f"with honest work and fair pricing. Talk to us directly on WhatsApp."
    )

    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{business}{(' - ' + city) if city else ''}</title>
<meta name="description" content="{_e(about[:150])}">
<style>
:root{{--accent:{spec.accent};--ink:#0b1220;--muted:#5b6577;--line:#e6e9f0;--bg:#ffffff;--soft:#f6f8fb}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:var(--ink);background:var(--bg);line-height:1.6}}
a{{color:inherit;text-decoration:none}}
.wrap{{width:min(1120px,92vw);margin:0 auto}}
header{{position:sticky;top:0;z-index:20;background:rgba(255,255,255,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}}
.nav{{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 0}}
.brand{{font-weight:800;font-size:1.1rem;letter-spacing:-.01em}}
.nav-links{{display:flex;gap:22px;font-size:.94rem;color:var(--muted)}}
.lang{{display:flex;gap:6px}}
.lang button{{border:1px solid var(--line);background:#fff;border-radius:999px;padding:5px 11px;font-size:.8rem;cursor:pointer;color:var(--muted)}}
.lang button[aria-pressed=true]{{background:var(--accent);color:#fff;border-color:var(--accent)}}
.hero{{padding:76px 0 60px;background:linear-gradient(180deg,var(--soft),#fff)}}
.badge{{display:inline-block;background:#e7f5f2;color:var(--accent);font-size:.78rem;font-weight:700;padding:6px 12px;border-radius:999px;margin-bottom:18px}}
h1{{font-size:clamp(2rem,5vw,3.3rem);line-height:1.1;letter-spacing:-.02em;max-width:20ch}}
.lede{{color:var(--muted);font-size:1.08rem;margin-top:16px;max-width:52ch}}
.hero-actions{{display:flex;flex-wrap:wrap;gap:12px;margin-top:28px}}
.btn{{display:inline-flex;align-items:center;gap:9px;padding:13px 22px;border-radius:12px;font-weight:650;font-size:.97rem;border:1px solid transparent;transition:transform .12s}}
.btn:hover{{transform:translateY(-1px)}}
.btn-primary{{background:var(--accent);color:#fff}}
.btn-ghost{{background:#fff;border-color:var(--line);color:var(--ink)}}
section{{padding:64px 0;border-top:1px solid var(--line)}}
h2{{font-size:1.55rem;letter-spacing:-.01em;margin-bottom:8px}}
.sub{{color:var(--muted);margin-bottom:30px}}
.grid{{display:grid;gap:18px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}}
.card{{border:1px solid var(--line);border-radius:16px;padding:22px;background:#fff;transition:box-shadow .15s}}
.card:hover{{box-shadow:0 10px 30px rgba(15,23,42,.07)}}
.card h3{{font-size:1.02rem;margin-bottom:6px}}
.card p{{color:var(--muted);font-size:.92rem}}
.about{{display:grid;gap:32px;grid-template-columns:1.15fr .85fr;align-items:start}}
@media(max-width:760px){{.about{{grid-template-columns:1fr}}}}
.panel{{background:var(--soft);border-radius:18px;padding:26px;border:1px solid var(--line)}}
.field{{display:block;margin-bottom:12px}}
.field span{{display:block;font-size:.82rem;color:var(--muted);margin-bottom:5px}}
.field input,.field textarea{{width:100%;padding:11px 13px;border:1px solid var(--line);border-radius:10px;font:inherit;font-size:.94rem;background:#fff}}
.field textarea{{min-height:88px;resize:vertical}}
footer{{padding:34px 0;border-top:1px solid var(--line);color:var(--muted);font-size:.87rem;display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between}}
.fab{{position:fixed;right:18px;bottom:18px;z-index:30;background:#25d366;color:#fff;border-radius:999px;padding:14px 20px;font-weight:700;box-shadow:0 12px 28px rgba(37,211,102,.36);display:flex;align-items:center;gap:8px}}
@media(max-width:760px){{.nav-links{{display:none}}}}
</style>
</head>
<body>
<header><div class="wrap nav">
  <div class="brand">{business}</div>
  <nav class="nav-links">
    <a href="#services" data-i18n="nav_services">{copy['nav_services']}</a>
    <a href="#about" data-i18n="nav_about">{copy['nav_about']}</a>
    <a href="#contact" data-i18n="nav_contact">{copy['nav_contact']}</a>
  </nav>
  <div class="lang" role="group" aria-label="Language">
    <button type="button" data-lang="en" aria-pressed="{'true' if lang == 'en' else 'false'}">EN</button>
    <button type="button" data-lang="hi" aria-pressed="{'true' if lang == 'hi' else 'false'}">हिं</button>
    <button type="button" data-lang="mr" aria-pressed="{'true' if lang == 'mr' else 'false'}">मरा</button>
  </div>
</div></header>

<div class="hero"><div class="wrap">
  <span class="badge" data-i18n="hero_badge">{copy['hero_badge']}</span>
  <h1 id="tagline">{_e(spec.tagline)}</h1>
  <p class="lede">{business}{(' &middot; ' + city) if city else ''} &mdash; {_e(about)}</p>
  <div class="hero-actions">
    <a class="btn btn-primary" href="https://wa.me/{wa}" target="_blank" rel="noopener" data-i18n="cta">{copy['cta']}</a>
    <a class="btn btn-ghost" href="tel:{tel}">{_e(spec.phone) or 'Call us'}</a>
  </div>
</div></div>

<section id="services"><div class="wrap">
  <h2 data-i18n="services_title">{copy['services_title']}</h2>
  <p class="sub" data-i18n="hours">{copy['hours']}</p>
  <div class="grid" id="service-grid">{services_html}</div>
</div></section>

<section id="about"><div class="wrap about">
  <div>
    <h2 data-i18n="about_title">{copy['about_title']}</h2>
    <p class="sub">{_e(about)}</p>
    <p class="sub">{_e(spec.address)}</p>
  </div>
  <div class="panel">
    <h3 style="margin-bottom:14px" data-i18n="contact_title">{copy['contact_title']}</h3>
    <p class="sub" style="margin-bottom:6px">{_e(spec.phone)}</p>
    <p class="sub">{_e(spec.email)}</p>
  </div>
</div></section>

<section id="contact"><div class="wrap">
  <h2 data-i18n="contact_title">{copy['contact_title']}</h2>
  <p class="sub" data-i18n="hours">{copy['hours']}</p>
  <form class="panel" id="book" style="max-width:560px">
    <label class="field"><span data-i18n="form_name">{copy['form_name']}</span><input name="name" required></label>
    <label class="field"><span data-i18n="form_phone">{copy['form_phone']}</span><input name="phone" inputmode="tel" required></label>
    <label class="field"><span data-i18n="form_message">{copy['form_message']}</span><textarea name="message"></textarea></label>
    <button class="btn btn-primary" type="submit" style="width:100%;justify-content:center" data-i18n="form_send">{copy['form_send']}</button>
  </form>
</div></section>

<footer><div class="wrap" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:10px">
  <span>&copy; <span id="yr"></span> {business}. <span data-i18n="footer">{copy['footer']}</span></span>
  <span>{_e(spec.city)}</span>
</div></footer>

<a class="fab" href="https://wa.me/{wa}" target="_blank" rel="noopener">WhatsApp</a>

<script>
const WA="{wa}";
const TAGLINES={taglines_json};
const SERVICES={services_json};
const T={json.dumps(COPY, ensure_ascii=False)};
function apply(lang){{
  document.documentElement.lang=lang;
  document.querySelectorAll('[data-i18n]').forEach(el=>{{
    const key=el.getAttribute('data-i18n');
    if(T[lang]&&T[lang][key])el.textContent=T[lang][key];
  }});
  document.querySelectorAll('.lang button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.lang===lang)));
  if(TAGLINES[lang])document.getElementById('tagline').textContent=TAGLINES[lang];
  const grid=document.getElementById('service-grid');
  grid.innerHTML=SERVICES.map(s=>`<article class="card"><h3>${{s[lang]||s.en}}</h3></article>`).join('');
  try{{localStorage.setItem('lang',lang)}}catch(e){{}}
}}
document.querySelectorAll('.lang button').forEach(b=>b.addEventListener('click',()=>apply(b.dataset.lang)));
document.getElementById('book').addEventListener('submit',ev=>{{
  ev.preventDefault();
  const f=new FormData(ev.target);
  const text=`${{T[document.documentElement.lang].form_name}}: ${{f.get('name')}}%0A${{T[document.documentElement.lang].form_phone}}: ${{f.get('phone')}}%0A${{T[document.documentElement.lang].form_message}}: ${{f.get('message')||'-'}}`;
  window.open(`https://wa.me/${{WA}}?text=${{text}}`,'_blank');
}});
document.getElementById('yr').textContent=new Date().getFullYear();
try{{const saved=localStorage.getItem('lang');if(saved&&T[saved])apply(saved);}}catch(e){{}}
</script>
</body>
</html>"""


PREVIEW_ROOT_NAME = "previews"


def write_site(spec: SiteSpec, root) -> tuple[str, str]:
    """Write the preview to <root>/previews/<slug>/index.html."""
    from pathlib import Path

    slug = slugify(spec.business_name, spec.city)
    directory = Path(root) / PREVIEW_ROOT_NAME / slug
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "index.html"
    target.write_text(render_site(spec), encoding="utf-8")
    return slug, str(target)
