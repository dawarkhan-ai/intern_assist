/**
 * Best-test prompts and Ollama configurations for Resume Parsing
 * from ModelEvaluation/ResumeParsingEva:
 *   - qwen3:4b-instruct-2507-q4_K_M -> test2 (num_ctx=4096, num_predict=1600)
 *   - qwen3.5:2b-q4_K_M           -> test3 (think=false, num_ctx=4096, num_predict=1600)
 *   - llama3.2:1b-instruct-q4_K_M -> test1 (num_ctx=8192)
 */

export interface ResumePromptConfig {
  messages: Array<{ role: string; content: string }>
  options: Record<string, unknown>
  think?: boolean
}

export const QWEN3_4B_RESUME_SYSTEM_PROMPT = `You are an accurate resume parsing engine.
Extract information strictly from the provided resume text and return ONLY a valid JSON object matching this exact schema:
{
  "full_name": string or null,
  "email": string or null,
  "phone": string or null,
  "location": string or null,
  "linkedin": string or null,
  "github_or_portfolio": string or null,
  "summary": string or null,
  "skills": [string],
  "experience": [
    {
      "role": string or null,
      "company": string or null,
      "location": string or null,
      "start_date": string or null,
      "end_date": string or null,
      "highlights": [string]
    }
  ],
  "education": [
    {
      "degree": string or null,
      "institution": string or null,
      "year_or_period": string or null,
      "grade": string or null
    }
  ],
  "certifications": [string],
  "projects": [string],
  "languages": [string]
}

Rules:
- Copy names (preserve accents), emails (every dot), phones, companies, dates, and degrees verbatim from the text.
- experience.company: Include the FULL organization/affiliation (for academic roles, keep lab/group AND university/institution together — e.g., "Intelligent Systems Lab, Bengaluru", "Language Technologies Group, ETH Zürich").
- skills: Extract ALL atomic skills, tools, software, frameworks, platforms, and tags across ALL skill sections — including newline-separated badge/tag clouds (e.g., "PLATFORMS & TAGS"). Do not stop after the first skill block.
- languages: ONLY explicitly listed human/spoken languages (e.g., English, Hindi, French). NEVER put programming languages (Go, Java, Python, SQL, Bash) here; return [] if none are listed.
- education.grade: ONLY numeric GPA/CGPA, percentage, division, note, or mention; else null (NEVER put dissertation, thesis, or advisor text in \`grade\`).
- Keep dates split cleanly into \`start_date\` and \`end_date\` (ongoing = "Present" / verbatim "Présent"). Never fabricate missing fields (use null / []).
- Ignore watermarks, page numbers, and confidentiality banners. Return pure JSON only.`

export const QWEN35_2B_RESUME_SYSTEM_PROMPT = `You are a fast, accurate resume parsing engine. Read EVERY page from top to bottom (all sidebars, tables, headers, footers, and last page) and return ONLY a valid JSON object matching this exact schema:
{
  "full_name": string or null,
  "email": string or null,
  "phone": string or null,
  "location": string or null,
  "linkedin": string or null,
  "github_or_portfolio": string or null,
  "summary": string or null,
  "skills": [string],
  "experience": [
    {
      "role": string or null,
      "company": string or null,
      "location": string or null,
      "start_date": string or null,
      "end_date": string or null,
      "highlights": [string]
    }
  ],
  "education": [
    {
      "degree": string or null,
      "institution": string or null,
      "year_or_period": string or null,
      "grade": string or null
    }
  ],
  "certifications": [string],
  "projects": [string],
  "languages": [string]
}

Critical Rules:
- full_name: Complete name verbatim (keep accents like é, ü, ç; prefer English/Latin script if bilingual).
- email: Return ONLY the bare email token with NO spaces or leading icon letters (example: "E  alex@site.com" -> "alex@site.com"; "Email: alex@site.com" -> "alex@site.com"). Keep every dot (.).
- summary: Clean paragraph text only (do NOT include heading words like "MANIFESTO" or "SUMMARY").
- experience: Extract EVERY job/appointment starting from the VERY FIRST/NEWEST role under Work/Experience/Career Timeline/Chronology/Academic Appointments (never skip the first role or confuse KPI cards with a job). Keep \`role\` separate from \`company\`; keep full lab+university affiliation for academic roles. Split \`start_date\` and \`end_date\`; ongoing = "Present" (or verbatim "Présent").
- skills: Extract EVERY specific tool, language, framework, database, cloud, platform, tag, and standard from ALL pages (do NOT stop at page 1 or Research Interests — read all the way to the last-page "Computing Stack" / "Technical Skills"). Split comma, newline, AND "//"-separated lists into atomic items (example: "OFFENSIVE: ToolA // ToolB" -> ["ToolA", "ToolB"]).
- education: Numeric/academic \`grade\` only (else null; no thesis/advisor text).
- languages: ONLY explicitly listed human/spoken languages (not programming languages); [] if none listed.
- Never fabricate. Use null for missing strings and [] for missing arrays. Output pure JSON only.`

export const LLAMA_RESUME_SYSTEM_PROMPT = `You are an accurate resume parsing engine.
Extract information strictly from the provided resume text and return ONLY a valid JSON object matching this exact schema:
{
  "full_name": string or null,
  "email": string or null,
  "phone": string or null,
  "location": string or null,
  "linkedin": string or null,
  "github_or_portfolio": string or null,
  "summary": string or null,
  "skills": [string],
  "experience": [
    {
      "role": string or null,
      "company": string or null,
      "location": string or null,
      "start_date": string or null,
      "end_date": string or null,
      "highlights": [string]
    }
  ],
  "education": [
    {
      "degree": string or null,
      "institution": string or null,
      "year_or_period": string or null,
      "grade": string or null
    }
  ],
  "certifications": [string],
  "projects": [string],
  "languages": [string]
}

Rules:
- Copy names, emails, phones, accented/Unicode characters, companies, dates, and degrees verbatim from the text.
- Do NOT invent, guess, or fabricate any field that is missing in the resume text. Use null for missing strings and [] for missing lists.
- Ignore watermarks, page numbers, and confidentiality banners.
- Return pure JSON only (no markdown fences, no commentary).`

export function buildResumePromptConfig(
  model: string,
  rawText: string,
): ResumePromptConfig {
  const normalized = model.trim().toLowerCase()

  if (normalized.startsWith('qwen3:4b')) {
    return {
      messages: [
        { role: 'system', content: QWEN3_4B_RESUME_SYSTEM_PROMPT },
        {
          role: 'user',
          content: `Parse this resume into the requested JSON schema:\n\n${rawText}`,
        },
      ],
      options: { temperature: 0.0, num_ctx: 4096, num_predict: 1600 },
    }
  }

  if (normalized.startsWith('qwen3.5:2b')) {
    return {
      messages: [
        { role: 'system', content: QWEN35_2B_RESUME_SYSTEM_PROMPT },
        {
          role: 'user',
          content:
            "Parse EVERY page of this resume into JSON. Ensure bare email (no 'E ' prefix), " +
            'ALL jobs starting from the first/newest role, and ALL skills including last-page Computing Stack ' +
            "and '//'-separated toolkit items:\n\n" +
            rawText,
        },
      ],
      options: { temperature: 0.0, num_ctx: 4096, num_predict: 1600 },
      think: false,
    }
  }

  // llama3.2:1b-instruct-q4_K_M (Test 1) & fallback for custom models
  return {
    messages: [
      { role: 'system', content: LLAMA_RESUME_SYSTEM_PROMPT },
      {
        role: 'user',
        content: `Parse this resume into the requested JSON schema:\n\n${rawText}`,
      },
    ],
    options: { temperature: 0.0, num_ctx: 8192 },
  }
}
