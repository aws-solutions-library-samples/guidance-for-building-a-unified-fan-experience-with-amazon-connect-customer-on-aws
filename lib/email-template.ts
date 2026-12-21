// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { EmailContent, SportPack } from './sports';

/** Escape text for an HTML email body. Sport packs are config a deployer edits, so their text is data, never markup. */
export function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

export const NOTICE = 'This is a test message from the Unified Fan Experience sample. You received it because you deployed the sample with this address.';

/** Connect fills this from the fan's profile when it sends. */
const FIRST_NAME = '{{Attributes.Customer.FirstName}}';

// AWS brand anchors and the Builder Violet mood. Solid colours only: Outlook drops CSS gradients.
const INK = '#161D26';
const MUTED = '#656871';
const PAGE = '#F3F3F7';
const PRIMARY = '#5724FF';
const ACCENT = '#8575FF';
const TINT = '#F6F5FF';
const LINE = '#DEDEE3';
const FONT = "'Amazon Ember', Arial, Helvetica, sans-serif";

/** The reserved example.com address the button links to. The sample has no real club site. */
export function ctaLink(pack: SportPack, slug: string): string {
  return `https://example.com/${encodeURIComponent(pack.id)}/${encodeURIComponent(slug)}`;
}

export interface RenderedEmail {
  readonly subject: string;
  readonly html: string;
  readonly plainText: string;
}

/**
 * One journey's email: a header with the competition, a headline, the message, a details panel,
 * a button, why the fan is receiving it, and the sample notice.
 *
 * Outlook-safe: table layout, inline styles, no CSS gradients, web fonts with Arial fallback,
 * and a 600 px column. Every value from the sport pack is escaped; only Connect's own
 * {{...}} message variables pass through, and Connect fills them from the profile at send time.
 */
export function renderEmail(pack: SportPack, slug: string, content: EmailContent): RenderedEmail {
  const e = escapeHtml;
  const headline = content.headline ?? content.subject;
  const subtitle = [pack.displayName, pack.season ? `Season ${pack.season}` : ''].filter(Boolean).join(' \u00b7 ');
  const link = ctaLink(pack, slug);
  const details = content.details ?? [];
  const why = `You are receiving this because you said yes to marketing email from the ${pack.competition}. `
    + 'Your latest preference is checked every time we build an audience.';

  // nosemgrep: javascript.lang.security.html-in-template-string.html-in-template-string -- every sport pack value is passed through e() (escapeHtml); the rest are fixed colour and font constants and Connect's {{...}} placeholder
  const rows = details.map(([label, value], i) => `
              <tr>
                <td style="padding:10px 16px;font:400 13px/1.4 ${FONT};color:${MUTED};width:38%;${i ? `border-top:1px solid ${LINE};` : ''}">${e(label)}</td>
                <td style="padding:10px 16px;font:700 14px/1.4 ${FONT};color:${INK};${i ? `border-top:1px solid ${LINE};` : ''}">${e(value)}</td>
              </tr>`).join('');

  // nosemgrep: javascript.lang.security.html-in-template-string.html-in-template-string -- every sport pack value is passed through e() (escapeHtml); the rest are fixed colour and font constants and Connect's {{...}} placeholder
  const eyebrowHtml = content.eyebrow ? `<div style="font:700 11px/1.2 ${FONT};letter-spacing:1px;text-transform:uppercase;color:${PRIMARY};padding-bottom:8px;">${e(content.eyebrow)}</div>` : '';
  // nosemgrep: javascript.lang.security.html-in-template-string.html-in-template-string -- every sport pack value is passed through e() (escapeHtml); the rest are fixed colour and font constants and Connect's {{...}} placeholder
  const detailsHtml = rows ? `
        <tr><td style="padding:20px 28px 4px;">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:${TINT};border-left:4px solid ${ACCENT};border-radius:8px;">${rows}
          </table>
        </td></tr>` : '';
  // nosemgrep: javascript.lang.security.html-in-template-string.html-in-template-string -- every sport pack value is passed through e() (escapeHtml); the rest are fixed colour and font constants and Connect's {{...}} placeholder
  const ctaHtml = content.cta ? `
        <tr><td style="padding:24px 28px 8px;">
          <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
            <td style="background:${PRIMARY};border-radius:8px;">
              <a href="${e(link)}" style="display:inline-block;padding:13px 24px;font:700 15px/1 ${FONT};color:#FFFFFF;text-decoration:none;">${e(content.cta)}</a>
            </td>
          </tr></table>
        </td></tr>` : '';

  // nosemgrep: javascript.lang.security.html-in-template-string.html-in-template-string -- every sport pack value is passed through e() (escapeHtml); the rest are fixed colour and font constants and Connect's {{...}} placeholder
  const html = `<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${e(content.subject)}</title></head>
<body style="margin:0;padding:0;background:${PAGE};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:${PAGE};">
    <tr><td align="center" style="padding:24px 12px;">
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;background:#FFFFFF;border-radius:12px;overflow:hidden;">
        <tr><td style="background:${INK};padding:20px 28px;">
          <div style="font:800 18px/1.2 ${FONT};color:#FFFFFF;">${e(pack.competition)}</div>
          <div style="font:400 12px/1.4 ${FONT};color:#CCCCD1;padding-top:2px;">${e(subtitle)}</div>
        </td></tr>
        <tr><td style="background:${PRIMARY};height:4px;line-height:4px;font-size:0;">&nbsp;</td></tr>
        <tr><td style="padding:28px 28px 8px;">
          ${eyebrowHtml}
          <h1 style="margin:0;font:800 26px/1.2 ${FONT};color:${INK};">${e(headline)}</h1>
          <p style="margin:16px 0 0;font:400 15px/1.55 ${FONT};color:${INK};">Hi ${FIRST_NAME},</p>
          <p style="margin:10px 0 0;font:400 15px/1.55 ${FONT};color:${INK};">${e(content.body)}</p>
        </td></tr>${detailsHtml}${ctaHtml}
        <tr><td style="padding:20px 28px 28px;">
          <p style="margin:0;padding-top:16px;border-top:1px solid ${LINE};font:400 12px/1.5 ${FONT};color:${MUTED};">${e(why)}</p>
        </td></tr>
      </table>
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;">
        <tr><td style="padding:16px 28px;">
          <p style="margin:0;font:400 11px/1.5 ${FONT};color:${MUTED};">${e(NOTICE)} ${e(pack.notice ?? '')}</p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>`;

  const plainText = [
    pack.competition.toUpperCase(),
    content.eyebrow ? content.eyebrow : '',
    headline,
    '',
    `Hi ${FIRST_NAME},`,
    '',
    content.body,
    '',
    ...details.map(([label, value]) => `${label}: ${value}`),
    ...(content.cta ? ['', `${content.cta}: ${link}`] : []),
    '',
    why,
    '',
    `${NOTICE} ${pack.notice ?? ''}`.trim(),
  ].filter((line, i, all) => !(line === '' && all[i - 1] === '')).join('\n');

  return { subject: content.subject, html, plainText };
}
