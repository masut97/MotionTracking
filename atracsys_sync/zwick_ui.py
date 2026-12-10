"""Small recording bar and editable, documented Zwick control settings."""
from pathlib import Path
import time

from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .external_control import CommandGate, RegistryControl, integer, recording_target, registry_path, reported_state


class ZwickController(QObject):
    def __init__(self, window, settings_layout):
        super().__init__(window)
        self.window=window
        self.gate=CommandGate()
        self.error=''
        self.last_status=0.
        self.preparing=False
        self.cancelled=False
        self._settings(settings_layout)
        self._recording_bar()
        self.timer=QTimer(self); self.timer.setInterval(250)
        self.timer.timeout.connect(self.refresh); self.timer.start()

    def busy(self):
        w=self.window
        return w.script_panel.pending is not None or w.recorder.stats().state!='Gestoppt'

    def _settings(self, layout):
        w=self.window
        save_group=QGroupBox('Manual recording destination',w)
        form=QFormLayout(save_group)
        form.addRow('File name',w.record_name_edit)
        folder=QWidget(save_group); row=QHBoxLayout(folder); row.setContentsMargins(0,0,0,0)
        row.addWidget(w.record_directory_edit,1); row.addWidget(w.record_browse_button)
        form.addRow('Export folder',folder)
        layout.addWidget(save_group)
        group=QGroupBox('Zwick / testXpert control',w)
        group.setObjectName('zwickSettings')
        box=QVBoxLayout(group)
        self.enabled=QCheckBox('Enable external control',group)
        self.enabled.setChecked(w.config.registry_control_enabled)
        box.addWidget(self.enabled)
        hint=QLabel('Use this registry path in testXpert. '
                    'Run testXpert and Motion Tracking under the same Windows account.',group)
        hint.setWordWrap(True); box.addWidget(hint)
        keyrow=QHBoxLayout()
        self.key=QLineEdit(w._external_control.display_path,group)
        self.key.setObjectName('zwickRegistryPath')
        keyrow.addWidget(self.key,1)
        copy=QPushButton('Copy path',group)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.key.text()))
        keyrow.addWidget(copy)
        self.save=QPushButton('Apply',group); self.save.clicked.connect(self.save_settings)
        keyrow.addWidget(self.save); box.addLayout(keyrow)
        table=QTableWidget(8,3,group); table.setObjectName('zwickProtocolTable')
        table.setHorizontalHeaderLabels(['Value','Type / example','Description'])
        rows=[('RecordingName','Text: Probe01_FE','Shared base name for CSV, TRA, and plots'),
              ('RecordingDirectory',r'Text: D:\Recordings','Absolute export path. Leave blank to use the manual folder.'),
              ('RecordingFrequencyHz','Text: 100','Whole number in Hz, without a unit suffix'),
              ('StartRecord','DWORD: 1','Set to 1 after writing the settings'),
              ('StopRecord','DWORD: 1','Stop recording or cancel preparation'),
              ('AppReady','DWORD: 1','Control interface ready. Camera readiness is checked separately.'),
              ('RecordingState','Text','Bereit / Vorbereitung / Aufnahme / Gespeichert / Fehler'),
              ('LastError / LastRecording','Text','Last error or most recently saved CSV')]
        for i,values in enumerate(rows):
            for j,value in enumerate(values):
                item=QTableWidgetItem(value); item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(i,j,item)
        table.verticalHeader().hide(); table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        table.setMinimumHeight(270); box.addWidget(table)
        foot=QLabel('Check AppReady → set StartRecord=0 → write the name, folder, and rate '
                    '→ set StartRecord=1 → wait for “Aufnahme” → set StopRecord=1 → wait for “Gespeichert”. '
                    'StartRecord=0 also stops recording or cancels preparation. '
                    'On error, reset StartRecord to 0, correct the problem, then set it to 1. '
                    'Existing recording files keep their names and contents.',group)
        foot.setWordWrap(True); box.addWidget(foot)
        self.feedback=QLabel('',group); self.feedback.setWordWrap(True); box.addWidget(self.feedback)
        layout.addWidget(group)

    def _recording_bar(self):
        w=self.window
        bar=w.findChild(QWidget,'recordingBar')
        row=bar.layout().itemAt(0).layout()
        devices=w.findChild(QWidget,'measurementMenuButton')
        while row.count():
            item=row.takeAt(0)
            if item.widget(): item.widget().hide()
        w.record_button.clicked.disconnect()
        w.record_button.clicked.connect(lambda: w._start_recording('ui'))
        w.record_button.setText('Start recording')
        w.stop_record_button=QPushButton('Stop recording',bar)
        w.stop_record_button.setObjectName('stopRecordingButton')
        w.stop_record_button.clicked.connect(self.stop)
        disabled='QPushButton:disabled { background:#182232; color:#74859a; border:1px solid #27364a; }'
        w.record_button.setStyleSheet('QPushButton { background:#245b93; color:white; border:1px solid #4481ba; padding:5px 11px; border-radius:6px; } '+disabled)
        w.stop_record_button.setStyleSheet('QPushButton { background:#94283d; color:white; border:1px solid #c04d62; padding:5px 11px; border-radius:6px; } '+disabled)
        spin=w.record_frequency_spin
        spin.setKeyboardTracking(False); spin.setSuffix(' Hz'); spin.setMinimumWidth(95)
        spin.lineEdit().setReadOnly(False)
        spin.setToolTip('Enter a whole number in Hz and press Enter.')
        bar.layout().setContentsMargins(8, 5, 8, 5)
        bar.layout().setSpacing(4)
        row.setSpacing(6)
        for widget in (w.record_button,w.stop_record_button):
            row.addWidget(widget); widget.show()
        row.addWidget(QLabel('Sample rate',bar)); row.addWidget(spin); spin.show()
        if devices: row.addWidget(devices); devices.show()
        row.addWidget(w.record_status_label,1); w.record_status_label.show()
        detail = QHBoxLayout()
        detail.setSpacing(10)
        self.summary=QLabel('',bar)
        self.summary.setMinimumWidth(0)
        from PySide6.QtWidgets import QSizePolicy
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary.setObjectName('recordingDestination')
        detail.addWidget(self.summary, 1)
        bar.layout().addLayout(detail)
        w.recording_detail_row = detail
        self.refresh()

    def save_settings(self):
        w=self.window
        if self.busy():
            self.feedback.setText('Stop recording or cancel preparation first.'); return
        try:
            path=registry_path(self.key.text())
            control=RegistryControl(path,self.enabled.isChecked(),w.record_frequency_spin.value())
            if control.last_error: raise OSError(control.last_error)
            # Preserve old key values and do not transfer outstanding commands.
            old=w._external_control
            old.write_app_ready(False)
            w._external_control=control
            w.config.registry_path=path; w.config.registry_control_enabled=control.enabled
            w._save_preferences()
            self.gate=CommandGate(); self.error=''
            control.write_app_ready(True)
            self.key.setText(control.display_path)
            self.feedback.setText('Settings saved. Use the path above in testXpert.')
        except (OSError,ValueError) as error:
            self.feedback.setText(str(error))

    def stop(self):
        w=self.window
        if w.script_panel.pending is not None:
            w.script_panel.cancel()
            w._external_control.write_start_record(False)
            self.error=''; self.preparing=False
            self.cancelled=True
            w._external_control.write_status('Gestoppt')
        else:
            w._stop_recording('zwick')
        self.refresh()

    def refresh(self):
        w=self.window
        busy=self.busy()
        w.record_button.setText('Start recording'); w.record_button.setEnabled(not busy)
        w.stop_record_button.setEnabled(busy)
        for widget in (w.record_name_edit,w.record_directory_edit,w.record_browse_button,w.record_frequency_spin):
            widget.setEnabled(not busy)
        self.key.setEnabled(not busy); self.enabled.setEnabled(not busy); self.save.setEnabled(not busy)
        name=w.record_name_edit.text(); directory=w.record_directory_edit.text()
        self.summary.setText(name)
        self.summary.setToolTip(f'{name}\n{directory}')

    def poll(self, now=None):
        w=self.window; control=w._external_control
        if not control.available: return
        try:
            values=control.values()
            action=self.gate.action(values,self.busy())
            # Acknowledge only after observing both reset signals and arming the gate.
            reset_token = values.get('StartResetToken', '')
            if (action == 'idle' and self.gate.armed and not self.busy()
                    and reset_token and values.get('StartResetAck') != reset_token):
                control._write('StartResetAck', reset_token, control.registry.REG_SZ)
            if action=='stop':
                self.stop(); control.write_start_record(False); control.clear_stop()
            elif action=='start':
                frequency=integer(values['RecordingFrequencyHz'],'RecordingFrequencyHz',1,w.record_frequency_spin.maximum())
                name,target=recording_target(values['RecordingName'],values['RecordingDirectory'] or w.record_directory_edit.text())
                w.record_frequency_spin.setValue(frequency)
                w.record_name_edit.setText(name); w.record_directory_edit.setText(str(target))
                self.error=''
                self.cancelled=False
                # Zwick requests an exact name. The legacy 'registry' start silently
                # adds suffixes, which would break matching with machine exports.
                w._start_recording('zwick', name_override=name)
                self.preparing=w.script_panel.pending is not None
                if not self.preparing and w.recorder.stats().state=='Gestoppt':
                    raise ValueError('Could not start: '+w.record_status_label.text())
            elif action=='idle' and not self.busy():
                frequency=integer(values['RecordingFrequencyHz'],'RecordingFrequencyHz',1,w.record_frequency_spin.maximum())
                if frequency!=w.record_frequency_spin.value():
                    w.record_frequency_spin.setValue(frequency)
            stats=w.recorder.stats()
            pending=w.script_panel.pending is not None
            if self.preparing and not pending:
                self.preparing=False
                if stats.state=='Gestoppt':
                    self.error=stats.last_error or 'Preparation failed or was canceled.'
            if stats.state!='Gestoppt':
                self.cancelled=False
            state=reported_state(stats,pending,self.cancelled,self.error)
            error=self.error or stats.last_error
            if action in {'start','stop'} or time.monotonic()-self.last_status>=1:
                control.write_status(state,last_recording=stats.csv_path if not self.busy() else '',last_error=error)
                control._write('StartResetSupported', 1, control.registry.REG_DWORD)
                guard = getattr(w, 'camera_guard', None)
                control._write('CameraReady', int(bool(guard and guard.ready())), control.registry.REG_DWORD)
                if control.last_error:
                    raise OSError(control.last_error)
                self.last_status=time.monotonic()
            if error:
                self.feedback.setText(error)
                w._set_recording_message(error,'error')
            elif action=='held' and not self.busy() and not self.gate.armed:
                self.feedback.setText('Set StartRecord to 0, then set it to 1 to start again.')
        except (OSError,ValueError) as error:
            self.error=str(error); self.feedback.setText(self.error)
            w._set_recording_message(self.error,'error')
            try: control.write_status('Fehler',last_error=self.error)
            except OSError: pass
        self.refresh()


def add_settings(window, tabs):
    page=QWidget(tabs); outer=QVBoxLayout(page)
    scroll=QScrollArea(page); scroll.setWidgetResizable(True)
    content=QWidget(); layout=QVBoxLayout(content)
    controller=ZwickController(window,layout)
    updater=window.update_controller
    group=QGroupBox('Software-Updates',content); box=QVBoxLayout(group)
    box.addWidget(updater.button); box.addWidget(updater.status); layout.addWidget(group)
    layout.addStretch(1); scroll.setWidget(content); outer.addWidget(scroll)
    tabs.addTab(page,'Settings')
    window.zwick_controller=controller
