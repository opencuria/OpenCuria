/**
 * Sanitizer for HTML rendered from untrusted markdown: agent output, prompts,
 * tool results and workspace files.
 *
 * Besides scripts, it removes everything that lets content style or place
 * itself outside its message on the app origin: style sheets and attributes,
 * the app's own utility classes (`fixed inset-0 z-50`), popovers, dialogs and
 * forms that submit elsewhere, and `data-*` hooks the app reads. Only the
 * `language-*` classes of code blocks survive. Links keep web, mail, phone,
 * file and blob URLs; `data:` URLs stay limited to media.
 */
import DOMPurify, { type Config } from 'dompurify'

const LANGUAGE_CLASS = /^language-[\w#+.-]+$/

// DOMPurify's own list keeps `data:` URLs for media (img, audio, video, ...).
const CONFIG: Config = {
  ALLOWED_URI_REGEXP: /^(?:(?:https?|ftp|mailto|tel|file|blob):|[^a-z]|[a-z+.-]+(?:[^a-z+.:-]|$))/i,
  ALLOW_DATA_ATTR: false,
  FORBID_TAGS: ['style', 'form', 'dialog'],
  FORBID_ATTR: ['style', 'popover', 'popovertarget', 'popovertargetaction'],
}

// An own instance, so the class hook never applies to other sanitizers.
const purifier = DOMPurify()
purifier.addHook('uponSanitizeAttribute', (_node, event) => {
  if (event.attrName !== 'class') return
  event.attrValue = event.attrValue
    .split(/\s+/)
    .filter((name) => LANGUAGE_CLASS.test(name))
    .join(' ')
  event.keepAttr = event.attrValue !== ''
})

/** The elements of `html` (rendered markdown) that are safe to show in the app. */
export function sanitizeMarkdownHtml(html: string): DocumentFragment {
  return (
    purifier.sanitize(html, { ...CONFIG, RETURN_DOM_FRAGMENT: true }) ??
    document.createDocumentFragment()
  )
}
