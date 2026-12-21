import re
import json
from db import get_connection

DEFAULT_COMPANY_INFO = {
    "company_name": "TyresVision",
    "phone_number": "+971 55 385 9285",
    "phone_call_number": "+971553859285",
    "whatsapp_number": "971553859285",
    "whatsapp_display_number": "+971 55 385 9285",
    "email": "care@tyresvision.com",
    "address": "Dubai, United Arab Emirates",
    "working_hours": "Mon - Sat: 8:00 AM - 8:00 PM"
}

DEFAULT_REVIEWER_SETTINGS = {
    "enabled": True,
    "name": {
        "en": "Sharvil Kumar",
        "ar": "شارفيل كومار"
    },
    "initials": "SK",
    "role": {
        "en": "Tyre Selection Specialist, TyresVision",
        "ar": "أخصائي اختيار الإطارات، تايرز فيجن"
    },
    "bio": {
        "en": "Sharvil Kumar oversees operations at TyresVision, helping customers find tyres that match their vehicle and budget. He ensures a smooth purchasing experience and trusted installation support.",
        "ar": "يشرف شارفيل كومار على العمليات في تايرز فيجن، لمساعدة العملاء في العثور على الإطارات المثالية التي تتطابق مع سياراتهم وميزانيتهم، مع ضمان تجربة شراء سلسة وخدمة تركيب معتمدة وموثوقة."
    }
}

# Margin added on top of Tyrescart's price during Product Sync (before VAT).
DEFAULT_MARGIN_SETTINGS = {"margin_percent": 0.0}
MARGIN_PERCENT_MIN = 0.0
MARGIN_PERCENT_MAX = 500.0
# Klever Settings > Checkout Config: where the storefront checkout runs.
#   drawer = all four steps in the cart side panel; page = cart review in the drawer, then /checkout.
CHECKOUT_TYPES = ("drawer", "page")
# Which button(s) product cards / product pages / Quick View show:
#   cart = quantity + Add to Cart; whatsapp = WhatsApp enquiry; enquiry = Contact Us (product enquiry form);
#   both = WhatsApp + Contact Us.
PRODUCT_BUTTONS = ("cart", "whatsapp", "enquiry", "both")
DEFAULT_CHECKOUT_SETTINGS = {"checkout_type": "drawer", "google_maps_key": "", "product_button": "cart"}


class Setting:
    TABLE = "settings"

    @staticmethod
    def _parse_val(raw):
        if raw is None:
            return None
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, str):
            s = raw.strip()
            if s.startswith("{") or s.startswith("["):
                try:
                    return json.loads(s)
                except Exception:
                    pass
            return raw
        return raw

    @staticmethod
    def _dump_val(val):
        if val is None:
            return None
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)
        return str(val)

    @classmethod
    def get(cls, key: str, default=None):
        conn = get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT value FROM settings WHERE `key` = %s LIMIT 1", (key,))
                row = cursor.fetchone()
                if not row or row.get("value") is None:
                    return default
                return cls._parse_val(row.get("value"))
        finally:
            conn.close()

    @classmethod
    def set(cls, key: str, value, group: str = "general") -> bool:
        dumped = cls._dump_val(value)
        conn = get_connection()
        try:
            with conn.cursor() as cursor:
                sql = """
                    INSERT INTO settings (`key`, `value`, `group`, created_at, updated_at)
                    VALUES (%s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON DUPLICATE KEY UPDATE
                        `value` = VALUES(`value`),
                        `group` = VALUES(`group`),
                        updated_at = CURRENT_TIMESTAMP
                """
                cursor.execute(sql, (key, dumped, group))
                conn.commit()
                return True
        finally:
            conn.close()

    @classmethod
    def get_reviewer_settings(cls, locale: str = None) -> dict:
        data = cls.get("reviewer_settings", DEFAULT_REVIEWER_SETTINGS)
        if not isinstance(data, dict):
            data = DEFAULT_REVIEWER_SETTINGS.copy()

        enabled_val = data.get("enabled", True)
        if isinstance(enabled_val, str):
            enabled = enabled_val.strip().lower() in ("true", "1", "yes")
        else:
            enabled = bool(enabled_val)

        name_val = data.get("name") or DEFAULT_REVIEWER_SETTINGS["name"]
        initials = str(data.get("initials") or DEFAULT_REVIEWER_SETTINGS["initials"]).strip()
        role_val = data.get("role") or DEFAULT_REVIEWER_SETTINGS["role"]
        bio_val = data.get("bio") or data.get("description") or DEFAULT_REVIEWER_SETTINGS["bio"]

        if locale:
            name_str = (name_val.get(locale) or name_val.get("en") or next(iter(name_val.values()), "")) if isinstance(name_val, dict) else str(name_val)
            role_str = (role_val.get(locale) or role_val.get("en") or next(iter(role_val.values()), "")) if isinstance(role_val, dict) else str(role_val)
            bio_str = (bio_val.get(locale) or bio_val.get("en") or next(iter(bio_val.values()), "")) if isinstance(bio_val, dict) else str(bio_val)

            return {
                "enabled": enabled,
                "name": name_str,
                "initials": initials,
                "role": role_str,
                "bio": bio_str
            }

        return {
            "enabled": enabled,
            "name": name_val if isinstance(name_val, dict) else {"en": str(name_val), "ar": str(name_val)},
            "initials": initials,
            "role": role_val if isinstance(role_val, dict) else {"en": str(role_val), "ar": str(role_val)},
            "bio": bio_val if isinstance(bio_val, dict) else {"en": str(bio_val), "ar": str(bio_val)}
        }

    @staticmethod
    def parse_margin_percent(raw):
        """A margin % as a float within the allowed range, or raise ValueError."""
        try:
            value = round(float(str(raw).strip().rstrip("%")), 2)
        except (TypeError, ValueError):
            raise ValueError("Margin must be a number.")
        if value != value or not (MARGIN_PERCENT_MIN <= value <= MARGIN_PERCENT_MAX):
            raise ValueError(f"Margin must be between {MARGIN_PERCENT_MIN:g}% and {MARGIN_PERCENT_MAX:g}%.")
        return value

    @classmethod
    def get_margin_settings(cls) -> dict:
        data = cls.get("margin_settings", DEFAULT_MARGIN_SETTINGS)
        if not isinstance(data, dict):
            data = DEFAULT_MARGIN_SETTINGS
        try:
            margin = cls.parse_margin_percent(data.get("margin_percent", 0))
        except ValueError:
            margin = DEFAULT_MARGIN_SETTINGS["margin_percent"]
        return {"margin_percent": margin}

    @classmethod
    def set_margin_settings(cls, margin_percent) -> dict:
        clean = {"margin_percent": cls.parse_margin_percent(margin_percent)}
        cls.set("margin_settings", clean, group="margin")
        return clean

    @classmethod
    def get_checkout_settings(cls) -> dict:
        """checkout_type: drawer / page. google_maps_key: browser key for the Pickup Location map
        (Maps JavaScript API + Places API (New)); empty = the field is a plain text box."""
        data = cls.get("checkout_settings", DEFAULT_CHECKOUT_SETTINGS)
        data = data if isinstance(data, dict) else {}
        kind = data.get("checkout_type")
        button = data.get("product_button")
        return {"checkout_type": kind if kind in CHECKOUT_TYPES else DEFAULT_CHECKOUT_SETTINGS["checkout_type"],
                "google_maps_key": str(data.get("google_maps_key") or "").strip(),
                "product_button": button if button in PRODUCT_BUTTONS else DEFAULT_CHECKOUT_SETTINGS["product_button"]}

    @classmethod
    def set_checkout_settings(cls, checkout_type, google_maps_key=None, product_button=None) -> dict:
        if checkout_type not in CHECKOUT_TYPES:
            raise ValueError("Choose Cart Drawer or Checkout Page.")
        current = cls.get_checkout_settings()
        if product_button is None:    # not sent: keep the saved choice
            product_button = current["product_button"]
        if product_button not in PRODUCT_BUTTONS:
            raise ValueError("Choose Add to Cart, WhatsApp, Contact Us or WhatsApp + Contact Us.")
        if google_maps_key is None:   # not sent: keep the saved key
            google_maps_key = current["google_maps_key"]
        google_maps_key = str(google_maps_key).strip()
        if google_maps_key and not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", google_maps_key):
            raise ValueError("That doesn't look like a Google Maps API key (it usually starts with AIza).")
        clean = {"checkout_type": checkout_type, "google_maps_key": google_maps_key, "product_button": product_button}
        cls.set("checkout_settings", clean, group="checkout")
        return clean

    @classmethod
    def get_company_info(cls) -> dict:
        import re
        data = cls.get("company_info", DEFAULT_COMPANY_INFO)
        if not isinstance(data, dict):
            data = DEFAULT_COMPANY_INFO.copy()

        company_name = str(data.get("company_name") or DEFAULT_COMPANY_INFO["company_name"]).strip()
        phone_number = str(data.get("phone_number") or DEFAULT_COMPANY_INFO["phone_number"]).strip()
        raw_call = str(data.get("phone_call_number") or phone_number or DEFAULT_COMPANY_INFO["phone_call_number"]).strip()
        phone_call_number = ("+" if raw_call.startswith("+") else "") + re.sub(r"[^\d]", "", raw_call)
        if not phone_call_number:
            phone_call_number = "+971553859285"

        raw_wa = str(data.get("whatsapp_number") or DEFAULT_COMPANY_INFO["whatsapp_number"]).strip()
        whatsapp_number = re.sub(r"[^\d]", "", raw_wa)
        if not whatsapp_number:
            whatsapp_number = "971553859285"

        whatsapp_display = str(data.get("whatsapp_display_number") or f"+{whatsapp_number}").strip()
        email = str(data.get("email") or DEFAULT_COMPANY_INFO["email"]).strip()
        address = str(data.get("address") or DEFAULT_COMPANY_INFO["address"]).strip()
        working_hours = str(data.get("working_hours") or DEFAULT_COMPANY_INFO["working_hours"]).strip()

        return {
            "company_name": company_name,
            "phone_number": phone_number,
            "phone": phone_number,
            "phone_call_number": phone_call_number,
            "phone_call": phone_call_number,
            "whatsapp_number": whatsapp_number,
            "whatsapp": whatsapp_number,
            "whatsapp_display_number": whatsapp_display,
            "whatsapp_display": whatsapp_display,
            "whatsapp_url": f"https://wa.me/{whatsapp_number}",
            "phone_url": f"tel:{phone_call_number}",
            "email": email,
            "address": address,
            "working_hours": working_hours,
        }

    @classmethod
    def set_company_info(cls, payload: dict) -> bool:
        if not isinstance(payload, dict):
            return False
        existing = cls.get("company_info", DEFAULT_COMPANY_INFO)
        if not isinstance(existing, dict):
            existing = DEFAULT_COMPANY_INFO.copy()
        clean_data = {
            "company_name": str(payload.get("company_name") or existing.get("company_name") or "TyresVision").strip(),
            "phone_number": str(payload.get("phone_number") or existing.get("phone_number") or "+971 55 385 9285").strip(),
            "phone_call_number": str(payload.get("phone_call_number") or existing.get("phone_call_number") or "+971553859285").strip(),
            "whatsapp_number": str(payload.get("whatsapp_number") or existing.get("whatsapp_number") or "971553859285").strip(),
            "whatsapp_display_number": str(payload.get("whatsapp_display_number") or existing.get("whatsapp_display_number") or "+971 55 385 9285").strip(),
            "email": str(payload.get("email") or existing.get("email") or "care@tyresvision.com").strip(),
            "address": str(payload.get("address") or existing.get("address") or "Dubai, United Arab Emirates").strip(),
            "working_hours": str(payload.get("working_hours") or existing.get("working_hours") or "Mon - Sat: 8:00 AM - 8:00 PM").strip()
        }
        return cls.set("company_info", clean_data, group="company")
