export type Lang = "en" | "am";
export type TabKey = "game" | "history" | "wallet" | "profile" | "admin";

export interface UserMe {
  id: number;
  telegram_user_id: number;
  username: string | null;
  first_name: string | null;
  last_name: string | null;
  phone_verified: boolean;
  masked_phone: string;
  main_balance_minor: number;
  reserved_balance_minor: number;
  is_admin: boolean;
  telebirr_merchant_phone: string;
  telebirr_merchant_name: string;
  min_withdrawal_minor: number;
}

export interface PrizeTier {
  rank: number;
  amount_minor: number;
}

export interface DrawWinnerPublic {
  rank: number;
  ticket_number: number;
  prize_minor: number;
  payout_status: string;
  public_display: string;
}

export interface Room {
  id: number;
  round_code: string;
  round_number: number;
  title: string;
  category_tag: string;
  capacity: number;
  tickets_sold: number;
  stake_minor: number;
  currency: string;
  max_picks_per_user: number | null;
  prize_tiers: PrizeTier[];
  total_prize_minor: number;
  collected_pot_minor: number;
  status: "draft" | "open" | "closed" | "drawn";
  close_mode: "manual" | "timer";
  duration_minutes: number | null;
  selection_ends_at: string | null;
  seconds_remaining: number | null;
  sold_numbers: number[];
  reserved_numbers: number[];
  my_numbers: number[];
  video_url: string | null;
  youtube_embed_id: string | null;
  has_telegram_video: boolean;
  draw: {
    id: number;
    winners: DrawWinnerPublic[];
    video_url: string | null;
    has_telegram_video: boolean;
    drawn_at: string;
  } | null;
}

export interface HistoryItem {
  id: number;
  room_id: number;
  room_title: string;
  round_code: string;
  ticket_number: number;
  stake_minor: number;
  status: "active" | "won" | "lost";
  win_rank: number | null;
  prize_won_minor: number;
  payout_status: string;
  issued_at: string;
  video_url: string | null;
  youtube_embed_id: string | null;
  has_telegram_video: boolean;
}

export interface HistoryResponse {
  summary: {
    total_tickets: number;
    total_wins: number;
    total_prizes_minor: number;
  };
  items: HistoryItem[];
}

export interface WalletData {
  main_balance_minor: number;
  reserved_balance_minor: number;
  min_withdrawal_minor: number;
  phone_verified: boolean;
  masked_phone: string;
  telebirr_merchant_phone: string;
  telebirr_merchant_name: string;
  transactions: Array<{
    id: number;
    tx_type: string;
    direction: string;
    amount_minor: number;
    balance_after_minor: number;
    reserved_after_minor: number;
    reference_code: string | null;
    note: string | null;
    created_at: string;
  }>;
  deposits: Array<{
    id: number;
    deposit_code: string;
    method: string;
    status: string;
    expected_amount_minor: number | null;
    credited_amount_minor: number | null;
    claimed_tx_ref: string | null;
    review_note: string | null;
    created_at: string;
  }>;
  withdrawals: Array<{
    id: number;
    withdrawal_code: string;
    amount_minor: number;
    destination_phone: string;
    status: string;
    payout_tx_ref: string | null;
    review_note: string | null;
    created_at: string;
  }>;
}

export interface AdminOverview {
  rooms: Room[];
  pending_deposits: Array<{
    id: number;
    deposit_code: string;
    method: string;
    status: string;
    expected_amount_minor: number | null;
    claimed_tx_ref: string | null;
    screenshot_caption: string | null;
    has_screenshot: boolean;
    user_phone: string | null;
    username: string | null;
    created_at: string;
  }>;
  pending_withdrawals: Array<{
    id: number;
    withdrawal_code: string;
    amount_minor: number;
    destination_phone: string;
    username: string | null;
    created_at: string;
  }>;
  phone_reservations: Array<{
    id: number;
    room_id: number;
    room_title: string;
    reservation_code: string;
    numbers: number[];
    buyer_name: string;
    buyer_phone: string | null;
    status: string;
    reverify_count: number;
    expires_at: string | null;
    seconds_remaining: number | null;
  }>;
  offline_payouts: Array<{
    ticket_id: number;
    room_id: number;
    room_title: string;
    ticket_number: number;
    win_rank: number | null;
    prize_won_minor: number;
    buyer_name: string;
    buyer_phone: string | null;
  }>;
  sms_transactions: Array<{
    id: number;
    tx_number: string;
    payer_masked_phone: string;
    amount_minor: number;
    status: string;
    matched_user_id: number | null;
    processed_at: string;
  }>;
}
