# imswitch/_data/libs

The classic ("Legacy DLL") MoNaLISA reconstruction used five Windows DLLs that
lived here (68 MB): `GPU_acc_recon.dll`, `cudart64_90.dll` and three OpenCV 3.4
DLLs. They are now an optional download:

    imswitch-monalisa-dlls fetch     # or: install --from <folder or zip>

puts them in the user folder (`ImSwitchConfig/libs/monalisa`). A folder here
that holds them is still used (a Windows bundle built with them, an older
install, a developer's copy: `.gitignore` and `MANIFEST.in` keep it out of
git and of every package). See `imswitch/improcess/reconstructors/monalisa/native_libs.py`.
