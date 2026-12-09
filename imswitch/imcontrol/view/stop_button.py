"""A plain Stop button showing the common Stop's stage (docs/gui.rst, "Stop")."""


def showStopStateOn(button, state, message='', *, idleText=None):
    """The common Stop's stage on a plain Stop button (the scan panels' look):
    ``'graceful'`` (``message``, clickable), ``'stopping'`` (not clickable),
    ``'failed'`` (clickable), ``'idle'`` (its own text and tooltip back)."""
    if button.property('stopIdleText') is None:
        button.setProperty('stopIdleText', idleText or button.text())
        button.setProperty('stopIdleTip', button.toolTip())
    if state == 'graceful':
        button.setText(message or 'Stopping… (click again to stop now)')
        button.setToolTip('Stops when the current unit is complete. Click again to stop now.')
        button.setEnabled(True)
    elif state == 'stopping':
        button.setText('Stopping…')
        button.setEnabled(False)
    elif state == 'failed':
        button.setText('Stop failed')
        button.setToolTip(f'Stop failed ({message}); see the log. Click to try again.'
                          if message else 'Stop failed; see the log. Click to try again.')
        button.setEnabled(True)
    else:
        button.setText(button.property('stopIdleText'))
        button.setToolTip(button.property('stopIdleTip') or '')


__all__ = ['showStopStateOn']
