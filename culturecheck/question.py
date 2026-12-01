"""The question vidra asks of every shot, registered with the library at
start-up.

Designed for a single VLM pass per shot within vidra's 12-field limit:
captures both cultural cues (setting, brands, unified cues, aesthetic,
on-screen text) and the creative/behavioral signals that drive real-world
social and video audience reach (format, caption style, tone, structured
perceived cast age/role, value proposition, and visual hook device).

People are described by approximate age band, gender presentation, role,
and look -- never identified by name from their face.
"""

from __future__ import annotations

from typing import Any

NAME = "culture_v2"

QUESTION: dict[str, Any] = {
    "instruction": (
        "These {n} keyframes are one shot of a video (an advert or creator video) "
        "spanning {span}. Extract both its cultural cues and its creative/audience "
        "signals as a performance media strategist would. Be specific and concrete: "
        "'a 1950s chrome roadside diner', not 'a restaurant'. Name a brand, place, "
        "work or person only when legible or clearly shown (logo, sign, caption, "
        "landmark); never guess a name and never identify a person from their face. "
        "Leave a list empty when the shot has nothing for it."),
    "fields": {
        "setting": {
            "type": "text",
            "about": "the kind of place, as specifically as the picture allows, "
                     "with its era or price point when visible",
        },
        "brands": {
            "type": "list",
            "about": "each brand visible or shown in the shot",
            "of": {
                "name": "the brand's name, as written or shown",
                "how": "logo, product, packaging, sign, caption, app UI, or vehicle",
                "detail": "what carries it: 'the cap', 'the phone screen', 'the grille'",
            },
        },
        "cues": {
            "type": "list",
            "about": "distinct cultural cues visible: named places, wardrobe styles, "
                     "food/drink, lifestyle activities, music/instruments, or works/references",
            "of": {
                "item": "specific concrete cue ('streetwear hoodie', 'Times Square', 'matcha latte')",
                "kind": "one of: place, wardrobe, food_drink, activity, reference, music",
                "detail": "style, subculture, era, or how it appears in the shot",
            },
        },
        "aesthetic": {
            "type": "text",
            "about": "the visual style and the era or scene it evokes, as a creative director would name it",
        },
        "on_screen_text": {
            "type": "list",
            "about": "taglines, subtitles, prices, offers, CTAs and other words on screen, verbatim",
        },
        "format": {
            "type": "text",
            "about": "the native production format of this shot",
            "one_of": [
                "ugc_selfie", "creator_vlog", "studio_tvc", "product_demo",
                "motion_graphics", "lifestyle_film", "screen_recording", "other",
            ],
        },
        "caption_style": {
            "type": "text",
            "about": "the style of on-screen text or subtitles in this shot",
            "one_of": [
                "none", "tiktok_kinetic", "clean_subtitles",
                "promo_banner", "editorial_minimal",
            ],
        },
        "tone": {
            "type": "text",
            "about": "the primary emotional or rhetorical tone of this shot",
            "one_of": [
                "humorous", "aspirational", "urgent_promo", "warm_family",
                "relatable_casual", "edgy_avant_garde", "informational",
            ],
        },
        "cast": {
            "type": "list",
            "about": "featured people on screen by approximate perceived age band and role (never identify by face)",
            "of": {
                "age_band": "one of: child, teen, 20s, 30s, 40s, 50s_plus",
                "gender": "male, female, or mixed/unclear",
                "role": "protagonist, creator_host, family, spokesperson, or background",
                "look": "brief styling/vibe note ('casual parent', 'high-fashion model', 'gen-z creator')",
            },
        },
        "value_prop": {
            "type": "text",
            "about": "the practical offer, product benefit, or life-stage trigger pitched in this shot "
                     "(e.g. 'discount deal', 'time-saving convenience', 'luxury status', or 'none')",
        },
        "hook_device": {
            "type": "text",
            "about": "what visually grabs or holds attention in this shot "
                     "(e.g. 'direct-to-camera eye contact', 'bold price/cash super', 'fast product reveal', 'slow atmospheric shot')",
        },
    },
    "summary": "brief",
}


def register() -> None:
    """Add (or refresh) the question. Idempotent: the same text hashes the same,
    so nothing already answered goes stale."""
    from vidra.video_rag import describe

    describe.add_question(NAME, QUESTION["instruction"], fields=QUESTION["fields"],
                          summary=QUESTION.get("summary"))
