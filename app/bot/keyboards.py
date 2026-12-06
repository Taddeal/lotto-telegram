"""Telegram reply and inline keyboard builders."""

from __future__ import annotations

import math

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

PAGE_SIZE = 25


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Persistent main menu reply keyboard."""
    return ReplyKeyboardMarkup(
        keyboard=[
            ["Register", "View Lottery"],
            ["Pick Numbers", "My Tickets"],
            ["Help"],
        ],
        resize_keyboard=True,
    )


def phone_share_keyboard() -> ReplyKeyboardMarkup:
    """One-time contact-share keyboard using Telegram verified phone sharing."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton("📱 Share My Phone Number", request_contact=True)],
            ["Help"],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def build_lottery_grid_keyboard(
    *,
    lottery_id: int,
    capacity: int,
    taken_numbers: set[int],
    reserved_numbers: set[int],
    page: int = 1,
    multi_mode: bool = False,
    selected_numbers: set[int] | None = None,
) -> InlineKeyboardMarkup:
    """Render paginated 5x5 grid of available (🟢), reserved (🟡), taken (🔴), and selected (☑️) numbers."""
    selected = selected_numbers or set()
    total_pages = max(1, math.ceil(capacity / PAGE_SIZE))
    safe_page = max(1, min(page, total_pages))

    start_num = (safe_page - 1) * PAGE_SIZE + 1
    end_num = min(capacity, safe_page * PAGE_SIZE)

    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []

    for num in range(start_num, end_num + 1):
        if num in taken_numbers:
            label = f"🔴{num}"
            cb = f"taken:{lottery_id}:{num}:{safe_page}"
        elif num in reserved_numbers:
            label = f"🟡{num}"
            cb = f"reserved:{lottery_id}:{num}:{safe_page}"
        elif multi_mode:
            if num in selected:
                label = f"☑️{num}"
            else:
                label = f"🟢{num}"
            cb = f"toggle:{lottery_id}:{num}:{safe_page}"
        else:
            label = f"🟢{num}"
            cb = f"pick:{lottery_id}:{num}:{safe_page}"

        current_row.append(InlineKeyboardButton(label, callback_data=cb))
        if len(current_row) == 5:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)

    if total_pages > 1:
        nav_prefix = "multipage" if multi_mode else "page"
        nav_row: list[InlineKeyboardButton] = []
        if safe_page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    "⬅️ Prev", callback_data=f"{nav_prefix}:{lottery_id}:{safe_page - 1}"
                )
            )
        nav_row.append(
            InlineKeyboardButton(
                f"Page {safe_page}/{total_pages}", callback_data="noop"
            )
        )
        if safe_page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    "Next ➡️", callback_data=f"{nav_prefix}:{lottery_id}:{safe_page + 1}"
                )
            )
        rows.append(nav_row)

    if multi_mode:
        rows.append(
            [
                InlineKeyboardButton(
                    f"✅ Place Order ({len(selected)})",
                    callback_data=f"create_order:{lottery_id}:{safe_page}",
                ),
                InlineKeyboardButton(
                    "🧹 Clear", callback_data=f"clear_cart:{lottery_id}:{safe_page}"
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    "🔙 Single Pick", callback_data=f"status:{lottery_id}:{safe_page}"
                ),
                InlineKeyboardButton(
                    "🔄 Refresh", callback_data=f"multipage:{lottery_id}:{safe_page}"
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    "🔢 Multi-Select", callback_data=f"multi:{lottery_id}:{safe_page}"
                ),
                InlineKeyboardButton(
                    "🔄 Refresh", callback_data=f"status:{lottery_id}:{safe_page}"
                ),
            ]
        )

    return InlineKeyboardMarkup(rows)


def order_actions_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Inline action buttons displayed on an unpaid order card."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🧾 Enter Tx ID", callback_data=f"enter_tx:{order_id}"
                ),
                InlineKeyboardButton(
                    "📸 Upload Screenshot", callback_data=f"upload_proof:{order_id}"
                ),
            ],
            [
                InlineKeyboardButton(
                    "❌ Cancel Order", callback_data=f"cancel_order:{order_id}"
                )
            ],
        ]
    )


def admin_order_review_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Inline approve/reject buttons sent to admins for manual payment review."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Approve Order", callback_data=f"pay_approve:{order_id}"
                ),
                InlineKeyboardButton(
                    "❌ Reject Order", callback_data=f"pay_reject:{order_id}"
                ),
            ]
        ]
    )
