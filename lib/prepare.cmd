@echo off
setlocal EnableExtensions
set "PATH=X:\Windows\System32;X:\Windows;X:\Windows\System32\wbem"
echo Starting WinPE
wpeinit
echo Loading storage driver
drvload X:\Drivers\vioscsi\vioscsi.inf > X:\driver-load.txt 2>&1
if errorlevel 1 goto fail
(
echo rescan
echo select disk 0
echo select partition 1
echo assign letter=S
echo select partition @OS_PART@
echo assign letter=W
echo list volume
echo exit
)>X:\letters.txt
echo Locating system and Windows volumes
diskpart /s X:\letters.txt >X:\parts.txt 2>&1
if errorlevel 1 goto fail
if not exist W:\Windows\System32\config\SYSTEM goto fail
if not exist S:\ goto fail
if exist W:\VPS2Windows goto fail
set "LOG=W:\VPS2Windows"
md "%LOG%"
if errorlevel 1 goto fail
copy X:\driver-load.txt "%LOG%\" >nul
copy X:\parts.txt "%LOG%\" >nul
md "%LOG%\scratch"
echo Adding VirtIO drivers
dism.exe /English /Image:W:\ /ScratchDir:%LOG%\scratch /Add-Driver /Driver:X:\Drivers /Recurse >"%LOG%\drivers.txt" 2>&1
if errorlevel 1 goto fail
dism.exe /English /Image:W:\ /Get-Drivers /Format:Table >"%LOG%\drivercheck.txt" 2>&1
if errorlevel 1 goto fail
echo Creating boot files for @FIRMWARE@
if "@FIRMWARE@"=="UEFI" goto efi
if not "@FIRMWARE@"=="BIOS" goto fail
bootsect.exe /nt60 S: /mbr /force >"%LOG%\bootsect.txt" 2>&1
if errorlevel 1 goto fail
bcdboot.exe W:\Windows /s S: /f BIOS >"%LOG%\boot.txt" 2>&1
if errorlevel 1 goto fail
if not exist S:\bootmgr goto fail
set "BCD=S:\Boot\BCD"
goto check

:efi
bcdboot.exe W:\Windows /s S: /f UEFI >"%LOG%\boot.txt" 2>&1
if errorlevel 1 goto fail
if not exist S:\EFI\Microsoft\Boot\bootmgfw.efi goto fail
if not exist S:\EFI\Boot md S:\EFI\Boot
if not exist S:\EFI\Boot\bootx64.efi copy /y S:\EFI\Microsoft\Boot\bootmgfw.efi S:\EFI\Boot\bootx64.efi
if not exist S:\EFI\Boot\bootx64.efi goto fail
set "BCD=S:\EFI\Microsoft\Boot\BCD"

:check
if not exist "%BCD%" goto fail
bcdedit.exe /store "%BCD%" /enum all >"%LOG%\bcdcheck.txt" 2>&1
if errorlevel 1 goto fail
>"%LOG%\ready.txt" echo VPS2WINDOWS-2022-@FIRMWARE@
wpeutil shutdown
exit /b 0

:fail
if defined LOG copy /y X:\Windows\Logs\DISM\dism.log "%LOG%\" >nul 2>&1
wpeutil shutdown
exit /b 1
