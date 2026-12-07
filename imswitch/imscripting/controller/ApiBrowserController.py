import os

from imswitch.imcommon.model import dirtools, initLogger
from imswitch.imscripting.model.apicatalog import (
    API_SECTION, HELPERS_SECTION, SetupValues, attachExamples, buildCatalog,
)
from .basecontrollers import ImScrWidgetController


def scriptsFolder():
    """ The folder the example scripts are read and opened from: the
    user's scripts folder, where ImSwitch copies the tutorials; without one,
    the copies shipped with ImSwitch. """
    userScripts = os.path.join(dirtools.UserFileDirs.Root, 'scripts')
    if os.path.isdir(userScripts):
        return userScripts
    return os.path.join(dirtools.DataFileDirs.Root, 'user_defaults', 'scripts')


class ApiBrowserController(ImScrWidgetController):
    """ Connected to ApiBrowserView: fills it from the live script scope
    and turns a selection into a call snippet. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)

        self._scriptsFolder = scriptsFolder()
        self._entries = {}
        self._setupValues = SetupValues(self._scriptScope.get('api'))
        self.refresh()

        self._widget.sigEntrySelected.connect(self.showEntry)
        self._widget.sigValuesChanged.connect(self._onValuesChanged)
        self._widget.sigInsertClicked.connect(self._commChannel.sigInsertCode)
        self._widget.sigExampleClicked.connect(self.openExample)

    def refresh(self):
        """ Reads the scope again and refills the browser. """
        entries = buildCatalog(self._scriptScope)
        try:
            attachExamples(entries, self._scriptsFolder)
        except OSError:
            self.__logger.warning('Could not read the example scripts', exc_info=True)
        self._entries = {entry.key: entry for entry in entries}
        for section in (API_SECTION, HELPERS_SECTION):
            rows = [
                (entry.path, entry.name, entry.key,
                 f'{entry.signatureText}\n\n{entry.summary}'.strip(),
                 f'{entry.callName} {entry.doc}')
                for entry in entries if entry.section == section
            ]
            self._widget.setEntries(section, rows)

    def entry(self, key):
        return self._entries.get(key)

    def showEntry(self, key):
        entry = self._entries.get(key)
        if entry is None:
            self._widget.showEntry(None)
            return
        choices = {parameter: [repr(v) for v in values]
                   for parameter, values in self._setupValues.choicesFor(entry).items()}
        snippet = entry.snippet({p: values[0] for p, values in choices.items()})
        self._widget.showEntry(key, signature=entry.signatureText, doc=entry.doc,
                               examples=entry.examples, choices=choices, snippet=snippet)

    def _onValuesChanged(self, key, values):
        entry = self._entries.get(key)
        if entry is not None:
            self._widget.setSnippet(entry.snippet(values))

    def openExample(self, relativePath):
        self._commChannel.sigOpenFileFromPath.emit(
            os.path.join(self._scriptsFolder, relativePath))


# Copyright (C) 2020-2021 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
