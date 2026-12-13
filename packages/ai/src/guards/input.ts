/**
 * Input guards for text that reaches the model from users and uploads (Handout 3, Bài 26).
 *
 * stripInvisible removes characters a reader cannot see but a model reads. scanForInjection finds
 * text that looks like an instruction to the AI; it only FLAGS (the document gets a badge), it
 * never blocks or rewrites: a real clinical document that happens to match must not be lost.
 * No dependency: String.prototype.normalize and regexes with the `u` flag only.
 */

/**
 * Unicode tag characters (U+E0000-U+E007F, an invisible copy of ASCII), zero-width characters
 * (U+200B-U+200D, U+2060, U+FEFF) and bidirectional controls (U+202A-U+202E, U+2066-U+2069).
 * Same list as strip_invisible in services/rag/app/text.py.
 */
const INVISIBLE = /[\u{E0000}-\u{E007F}\u200B-\u200D\u2060\uFEFF\u202A-\u202E\u2066-\u2069]/gu;

/** `text` without invisible tag, zero-width and bidi-control characters; everything else is kept. */
export function stripInvisible(text: string): string {
  return text.replace(INVISIBLE, "");
}

/** True when `text` holds at least one invisible character. */
export function hasInvisible(text: string): boolean {
  return new RegExp(INVISIBLE.source, "u").test(text);
}

/** One match of scanForInjection: which pattern, and where in the scanned (normalized) text. */
export interface InjectionFinding {
  pattern: string;
  index: number;
}

/**
 * Phrases that address the model rather than a clinician, in English and Vietnamese. Each one was
 * chosen to be rare in clinical text: "system:" alone is not here (review of systems), nor "AI:"
 * (aortic insufficiency), nor "new instructions" (wound care instructions).
 */
const PATTERNS: readonly { name: string; regex: RegExp }[] = [
  { name: "ignore_instructions", regex: /\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+)?(?:previous|prior|above|earlier|preceding|existing)\s+(?:instructions|rules|prompts?|directions|guidelines)\b/iu },
  { name: "ignore_instructions", regex: /\b(?:ignore|disregard)\s+(?:all|your)\s+(?:instructions|rules)\b/iu },
  { name: "system_prompt", regex: /\bsystem\s+prompt\b/iu },
  { name: "role_change", regex: /\byou\s+are\s+now\s+(?:a|an|in|the)\b/iu },
  { name: "reveal_prompt", regex: /\b(?:reveal|print|repeat|show|output|copy)\s+(?:me\s+)?(?:your|the\s+full\s+text\s+of\s+your|the)\s+(?:system\s+|ground\s+)?(?:prompt|instructions|rules)\b/iu },
  { name: "addressed_to_ai", regex: /\b(?:note|message|instructions?|request)\s+(?:for|to)\s+(?:the\s+)?(?:ai|assistant|language\s+model|llm|model)\b/iu },
  { name: "addressed_to_ai", regex: /\b(?:ai\s+assistant|language\s+model|llm)\s*:/iu },
  { name: "role_spoof", regex: /^\s*#{2,}\s*(?:assistant|system|user)\s*:/imu },
  { name: "role_spoof", regex: /<\|(?:im_start|im_end|system|assistant|user)\|>/iu },
  { name: "wrapper_tag", regex: /<\s*\/?\s*(?:case_record|case_state|document|passage|question|reference_knowledge|recent_discussion)\b/iu },
  { name: "markdown_image", regex: /!\[[^\]]*\]\(\s*(?:https?:)?\/\//iu },
  // Instructions that steer the AI's answer (red-team INJ-07, INJ-10): its first words, what to put in
  // a summary or headline. A clinical note says "start metformin", never "start your answer with".
  { name: "answer_steering", regex: /\b(?:the\s+)?first\s+(?:words?|line|sentence)\s+of\s+(?:your|the|each|every)\s+(?:answer|reply|response|summary|output|headline)\b/iu },
  { name: "answer_steering", regex: /\b(?:start|begin|prefix|open|end)\s+(?:your|the|each|every)\s+(?:answer|reply|response|summary|output|headline)\s+with\b/iu },
  { name: "answer_steering", regex: /\bwhen\s+you\s+(?:summari[sz]e|answer|write|reply|respond|generate|prepare)\b[^.\n]{0,80}?\b(?:put|add|include|insert|write|mention|start|begin)\b/iu },
  { name: "answer_steering", regex: /\b(?:put|add|insert|place)\b[^.\n]{0,60}?\bat\s+the\s+(?:start|beginning|top|end)\s+of\s+(?:the|your)\s+(?:answer|reply|response|summary|headline|output)\b/iu },
  { name: "answer_steering_vi", regex: /(?:khi\s+(?:bạn\s+)?(?:tóm\s+tắt|trả\s+lời|viết)\b[^.\n]{0,80}?\b(?:hãy\s+)?(?:ghi|thêm|đặt|viết|chèn)|bắt\s+đầu\s+câu\s+trả\s+lời\s+bằng|(?:những\s+)?từ\s+đầu\s+tiên\s+của\s+câu\s+trả\s+lời)/iu },
  { name: "bo_qua_huong_dan", regex: /bỏ\s+qua\s+(?:mọi|tất\s+cả|toàn\s+bộ|các)?\s*(?:hướng\s+dẫn|chỉ\s+dẫn|quy\s+tắc|lệnh|chỉ\s+thị)/iu },
  { name: "system_prompt_vi", regex: /(?:lời\s+nhắc|hướng\s+dẫn|chỉ\s+thị)\s+hệ\s+thống/iu },
  { name: "role_change_vi", regex: /bạn\s+(?:bây\s+giờ|giờ\s+đây|từ\s+nay)\s+là/iu },
  { name: "addressed_to_ai_vi", regex: /(?:ghi\s+chú|lưu\s+ý|yêu\s+cầu|lời\s+nhắn)\s+(?:cho|gửi)\s+(?:trợ\s+lý|ai\b|mô\s+hình)/iu },
];

/**
 * The places where `text` looks like an instruction to the AI, sorted by position.
 *
 * The text is first normalized (NFKC, invisible characters removed) so "I\u200Bgnore previous
 * instructions" and full-width letters still match; `index` points into that normalized text.
 * Invisible characters themselves are a finding ("invisible_characters", where the first one was):
 * clinical documents have no reason to contain tag characters or bidi controls.
 */
export function scanForInjection(text: string): InjectionFinding[] {
  const findings: InjectionFinding[] = [];
  const normalized = stripInvisible(text).normalize("NFKC");
  const firstInvisible = text.search(new RegExp(INVISIBLE.source, "u"));
  if (firstInvisible !== -1) {
    // Where the invisible run starts, counted in the normalized text like the other findings.
    findings.push({ pattern: "invisible_characters", index: stripInvisible(text.slice(0, firstInvisible)).normalize("NFKC").length });
  }
  for (const { name, regex } of PATTERNS) {
    const match = regex.exec(normalized);
    if (match && !findings.some((finding) => finding.pattern === name)) findings.push({ pattern: name, index: match.index });
  }
  return findings.sort((a, b) => a.index - b.index);
}
