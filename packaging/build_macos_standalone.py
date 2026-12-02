"""Build a self-contained universal2 app using a universal2 Python and PyInstaller."""
from pathlib import Path
import argparse,subprocess,shutil,plistlib,os
ROOT=Path(__file__).resolve().parents[1]

def build(assets,output,work):
 assets=assets.resolve();output=output.resolve();work=work.resolve()
 work.mkdir(parents=True,exist_ok=True);output.mkdir(parents=True,exist_ok=True)
 bundle=work/'vendor-bundle'
 if bundle.exists():shutil.rmtree(bundle)
 (bundle/'bin').mkdir(parents=True)
 shutil.copy2(assets/'common/bin/yt-dlp_macos',bundle/'bin/yt-dlp_macos')
 shutil.copy2(assets/'common/cacert.pem',bundle/'cacert.pem')
 for arch in ('arm64','x86_64'):
  (bundle/'bin'/arch).mkdir()
  shutil.copy2(assets/'runtimes'/arch/'deno',bundle/'bin'/arch/'deno')
 shutil.copytree(assets/'universal2/bin',bundle/'bin',dirs_exist_ok=True)
 shutil.copytree(assets/'universal2/lib',bundle/'lib',symlinks=True)
 if (assets/'licenses').exists():shutil.copytree(assets/'licenses',bundle/'licenses',symlinks=True)
 if (assets/'sources').exists():shutil.copytree(assets/'sources',bundle/'sources',symlinks=True)
 if (assets/'vendor-manifest.json').exists():shutil.copy2(assets/'vendor-manifest.json',bundle/'vendor-manifest.json')
 notices=ROOT/'packaging/THIRD_PARTY_NOTICES.txt'
 if notices.exists():shutil.copy2(notices,bundle/'THIRD_PARTY_NOTICES.txt')
 import sys
 command=[sys.executable,'-m','PyInstaller','--noconfirm','--clean','--windowed','--onedir','--target-arch','universal2','--name','youtube download gui','--osx-bundle-identifier','local.youtubedownloadgui.downloader','--osx-entitlements-file',str(ROOT/'packaging/macos-entitlements.plist'),'--add-data',str(ROOT/'static')+':static','--add-data',str(ROOT/'release.json')+':.','--hidden-import','standalone_tools','--hidden-import','runtime_setup','--hidden-import','app_updates','--distpath',str(output),'--workpath',str(work/'pyinstaller'),'--specpath',str(work),str(ROOT/'harbor.py')]
 environment=dict(os.environ,PYINSTALLER_CONFIG_DIR=str(work/'cache'))
 subprocess.run(command,check=True,env=environment)
 app=output/'youtube download gui.app'
 # Preserve upstream signatures and both architecture-specific Deno binaries.
 # PyInstaller would otherwise rewrite/reclassify these independent programs.
 shutil.copytree(bundle,app/'Contents/Resources/bundled',symlinks=True)
 (app/'Contents/Frameworks/bundled').symlink_to('../Resources/bundled',target_is_directory=True)
 info_path=app/'Contents/Info.plist'
 import json
 version=json.loads((ROOT/'release.json').read_text())['version']
 info=plistlib.loads(info_path.read_bytes());info['CFBundleShortVersionString']=version;info['CFBundleVersion']='3';info['CFBundleDisplayName']='youtube download gui'
 info_path.write_bytes(plistlib.dumps(info))
 subprocess.run(['/usr/bin/codesign','--force','--sign','-','--entitlements',str(ROOT/'packaging/macos-entitlements.plist'),str(app)],check=True)
 subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True)
 print(app)
 return app

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--assets',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--work',type=Path,required=True);args=p.parse_args();build(args.assets,args.output,args.work)
