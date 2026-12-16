import { Modal } from '../components/Modal';

const SHORTCUTS: Array<{ keys: string[]; action: string; detail: string }> = [
  { keys: ['Space'], action: 'Play / pause', detail: 'Toggles the active player, or both sides in Compare. Native button activation is preserved when a button is focused.' },
  { keys: ['←', '→'], action: 'Step 0.1 seconds', detail: 'Works when the player stage or Compare controls are focused, and natively on focused scrubbers and range handles.' },
  { keys: ['Shift', '←/→'], action: 'Step 1 second', detail: 'On a focused player, Compare controls, or a focused timeline range handle.' },
  { keys: ['J'], action: 'Previous attempt', detail: 'Selects the previous attempt in chronological source order and moves the playhead to it.' },
  { keys: ['K'], action: 'Next attempt', detail: 'Selects the next attempt in chronological source order.' },
  { keys: ['C'], action: 'Compare', detail: 'Opens Compare with the default pair and both takes paused at the shared submit action.' },
  { keys: ['Enter'], action: 'Apply range', detail: 'On a focused timeline in/out handle, applies the pending range edit.' },
  { keys: ['Esc'], action: 'Discard / close', detail: 'On a timeline handle, discards an unapplied draft. In a dialog, closes it.' },
  { keys: ['?'], action: 'This help', detail: 'Opens this shortcut list when focus is not in a text field.' },
];

export function ShortcutsModal({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" eyebrow="Review workspace" onClose={onClose} size="md">
      <p className="shortcut-intro">
        Shortcuts never fire while you are typing in a text field, select, or content-editable area, and Space is not
        hijacked when a button or link is focused.
      </p>
      <table className="shortcut-table">
        <thead>
          <tr>
            <th scope="col">Keys</th>
            <th scope="col">Action</th>
            <th scope="col">Detail</th>
          </tr>
        </thead>
        <tbody>
          {SHORTCUTS.map((row) => (
            <tr key={row.action}>
              <td>
                <span className="shortcut-keys">
                  {row.keys.map((k) => (
                    <kbd key={k}>{k}</kbd>
                  ))}
                </span>
              </td>
              <td>
                <strong>{row.action}</strong>
              </td>
              <td>{row.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="modal-actions">
        <button type="button" className="btn btn-primary" onClick={onClose} data-autofocus>
          Close
        </button>
      </div>
    </Modal>
  );
}
