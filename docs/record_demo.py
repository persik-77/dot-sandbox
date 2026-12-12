"""Capture actual CLI stdout on disposable data only. No desktop capture."""
from pathlib import Path
import os
import shutil
import subprocess as sp
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    if not shutil.which("ffmpeg"):
        raise SystemExit("Install ffmpeg with drawtext on a separate recording machine")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(PATH=os.environ["PATH"],HOME=tmp,DOT_HOME=str(root/"state"),GIT_CONFIG_NOSYSTEM="1")
        repo = root/"practice"
        shutil.copytree(ROOT/"examples/python-bot",repo)
        def run(*cmd):
            return sp.check_output(cmd,cwd=repo,env=env,text=True,stderr=sp.STDOUT)
        run("git","init","-q","--template=")
        run("git","add","bot.py","test_bot.py")
        run("git","-c","user.name=Demo","-c","user.email=demo@example.invalid","commit","-qm","fixture")
        clips=[]
        for i,args in enumerate([["init","practice","--yes"],["preview","practice"],["dashboard","--once"]]):
            output=run(sys.executable,"-IB",str(ROOT/"dot.py"),*args)
            (repo/"frame").write_text("$ dot "+" ".join(args)+"\n\n"+output[-680:])
            clip=str(i)+".mp4"
            run("ffmpeg","-v","error","-f","lavfi","-i","color=c=0x10182d:s=1280x900:d=4",
                "-vf","drawtext=textfile=frame:expansion=none:fontcolor=white:fontsize=19:x=35:y=25",
                "-c:v","libx264",clip)
            clips.append("file "+clip)
        (repo/"list").write_text("\n".join(clips))
        run("ffmpeg","-v","error","-n","-f","concat","-i","list","-c","copy",str(ROOT/"docs/demo.mp4"))
        run("ffmpeg","-v","error","-n","-i",str(ROOT/"docs/demo.mp4"),"-vf","fps=3,scale=900:-1",str(ROOT/"docs/demo.gif"))


if __name__=="__main__":
    main()
