; The Windows installer of the Ymir desktop app (NSIS 3). One file, no administrator rights: it installs for the
; current user. Built by the desktop workflow:
;     makensis /DVERSION=0.1.0 /DSRC=build\dist\Ymir /DOUT=out\Ymir-Setup-x64.exe packaging\desktop\installer.nsi
; Uninstall removes the program folder, the Start menu shortcut and the uninstall entry. It never touches the
; office data in %USERPROFILE%\.ymir and says so.
;
; Texts a person reads come from the text slots (uninstall.data_note). An empty slot shows its id.

Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
ManifestDPIAware true

!ifndef SLOT_DATA_NOTE
  !define SLOT_DATA_NOTE "[uninstall.data_note]"
!endif
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Ymir"

Name "Ymir"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\Ymir"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "Ymir"
VIAddVersionKey "FileDescription" "Ymir"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "MIT License"
!if /FileExists "${__FILEDIR__}\icon.ico"
  Icon "${__FILEDIR__}\icon.ico"
  UninstallIcon "${__FILEDIR__}\icon.ico"
!endif

Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

Function CloseRunning
  ; a running Ymir holds its files: ask its window to close, then wait a moment
  nsExec::Exec 'taskkill /IM ymir-desktop.exe'
  Sleep 1500
FunctionEnd

Function un.CloseRunning
  nsExec::Exec 'taskkill /IM ymir-desktop.exe'
  Sleep 1500
  nsExec::Exec 'taskkill /F /IM ymir-desktop.exe'
  nsExec::Exec 'taskkill /F /IM ymir.exe'
FunctionEnd

Section "Ymir"
  Call CloseRunning
  RMDir /r "$INSTDIR\_internal"          ; an update: no file of the old version stays
  SetOutPath "$INSTDIR"
  File /r "${SRC}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall Ymir.exe"
  CreateShortcut "$SMPROGRAMS\Ymir.lnk" "$INSTDIR\ymir-desktop.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "Ymir"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "Publisher" "Ymir"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\ymir-desktop.exe"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall Ymir.exe"'
  WriteRegStr HKCU "${KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall Ymir.exe" /S'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd

Function .onInstSuccess
  IfSilent +2
  Exec '"$INSTDIR\ymir-desktop.exe"'
FunctionEnd

Section "Uninstall"
  Call un.CloseRunning
  RMDir /r "$INSTDIR"
  RMDir "$LOCALAPPDATA\Programs"         ; only when the installer made it and nothing else is in it (no /r)
  Delete "$SMPROGRAMS\Ymir.lnk"
  DeleteRegKey HKCU "${KEY}"
  IfSilent +2
  MessageBox MB_OK "${SLOT_DATA_NOTE}$\r$\n$PROFILE\.ymir"
SectionEnd
