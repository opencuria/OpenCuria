import type { editor, IDisposable } from 'monaco-editor/editor.js'
import type { LanguageServiceDefaults } from 'monaco-editor/languages/features/typescript/register.js'

/** How long Monaco's CSS, HTML and JSON workers stay idle before they stop. */
const STOP_WHEN_IDLE_FOR = 2 * 60 * 1000

type ShownModel = Pick<
  editor.ITextModel,
  'getLanguageId' | 'isAttachedToEditor' | 'onDidChangeAttached'
>
interface EditorModels {
  getModels: () => ShownModel[]
  onDidCreateModel: (listener: (model: ShownModel) => void) => IDisposable
}
type Defaults = Pick<
  LanguageServiceDefaults,
  'getDiagnosticsOptions' | 'setDiagnosticsOptions' | 'setWorkerOptions' | 'workerOptions'
>

/**
 * Stop the TypeScript and JavaScript workers once no editor has shown such a
 * file for a while. Monaco stops its other language workers itself but keeps
 * these, about 100 MB each, until the page closes.
 */
export function stopIdleTypeScriptWorkers(
  { getModels, onDidCreateModel }: EditorModels,
  {
    typescriptDefaults,
    javascriptDefaults,
  }: Record<'typescriptDefaults' | 'javascriptDefaults', Defaults>,
): void {
  const watched = { typescript: typescriptDefaults, javascript: javascriptDefaults }
  for (const [language, defaults] of Object.entries(watched)) {
    // Files in hidden tabs are checked when they show again, not in the background.
    defaults.setDiagnosticsOptions({ ...defaults.getDiagnosticsOptions(), onlyVisible: true })
    const shown = () =>
      getModels().some((model) => model.getLanguageId() === language && model.isAttachedToEditor())
    let timer: ReturnType<typeof setTimeout> | undefined
    onDidCreateModel((model) => {
      if (model.getLanguageId() !== language) return
      model.onDidChangeAttached(() => {
        clearTimeout(timer)
        if (shown()) return
        timer = setTimeout(() => {
          // Setting any option stops the worker; the next request starts a new one.
          defaults.setWorkerOptions(defaults.workerOptions)
        }, STOP_WHEN_IDLE_FOR)
      })
    })
  }
}
