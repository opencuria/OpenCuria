import { afterEach, describe, expect, it } from 'vitest'

import { copyWithExecCommand } from './clipboardWrite'

const ownExecCommand = Object.getOwnPropertyDescriptor(document, 'execCommand')

function stubExecCommand(value: unknown): void {
  Object.defineProperty(document, 'execCommand', { configurable: true, value })
}

/** Select the text of a paragraph, as a user would before copying elsewhere. */
function selectParagraph(): Text {
  const paragraph = document.createElement('p')
  paragraph.textContent = 'selected by the user'
  document.body.appendChild(paragraph)
  const range = document.createRange()
  range.selectNodeContents(paragraph)
  const selection = document.getSelection()
  selection?.removeAllRanges()
  selection?.addRange(range)
  const text = paragraph.firstChild
  if (!(text instanceof Text)) throw new Error('paragraph has no text node')
  return text
}

afterEach(() => {
  if (ownExecCommand) Object.defineProperty(document, 'execCommand', ownExecCommand)
  else Reflect.deleteProperty(document, 'execCommand')
  document.body.replaceChildren()
})

describe('copyWithExecCommand', () => {
  it('reports failure and restores the selection when the browser has no execCommand', () => {
    const text = selectParagraph()
    stubExecCommand(undefined)
    expect(copyWithExecCommand('payload')).toBe(false)
    const selection = document.getSelection()
    expect(selection?.rangeCount).toBe(1)
    expect(selection?.getRangeAt(0).startContainer.contains(text)).toBe(true)
    expect(document.body.querySelectorAll('span')).toHaveLength(0)
  })
})
