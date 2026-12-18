"""Procedural striker, latch and bronze resonances. No samples."""
import numpy as np
from scipy import signal
from scipy.io import wavfile
from pathlib import Path
rng=np.random.default_rng(140)
sr=44100
x=np.zeros(int(sr*1.36))
def strike(start,base,amp,decay,hard):
    y=x[int(sr*start):]
    t=np.arange(len(y))/sr
    for mul,weight,d in [(1,.85,1),(1.003,.32,.94),(2.005,.52,.74),(2.71,.23,.39),(4.08,.13,.29),(5.38,.09,.23)]:
        y+=amp*weight*np.sin(2*np.pi*base*mul*t+rng.random()*4)*np.exp(-t/(d*decay))*(1-np.exp(-t/.003))
    click=signal.sosfilt(signal.butter(2,[700,5400],fs=sr,btype='band',output='sos'),rng.normal(size=len(y)))
    y+=click*hard*np.exp(-t/.014)*(1-np.exp(-t/.0007))
# A spring catch drops against a suspended, slightly asymmetric metal plate.
strike(.006,146,.42,.047,.33)
strike(.034,243,.21,.034,.18)
strike(.132,178,.49,.072,.25)
for freq,gain,tau in [(512,.57,.27),(515.3,.31,.23),(783,.18,.135),(1206,.24,.22),
                      (1635,.13,.09),(2177,.11,.056),(2938,.08,.07),(3741,.037,.041)]:
    start=.138+rng.uniform(0,.002)
    t=np.maximum(0,np.arange(len(x))/sr-start)
    x+=gain*np.sin(t*2*np.pi*freq+rng.random()*5)*np.exp(-t/tau)*(1-np.exp(-t/.0023))
room=rng.normal(size=sr//3)*np.exp(-np.arange(sr//3)/(sr*.071))
room[:920]=0
x+=signal.fftconvolve(x,room/np.linalg.norm(room))[:len(x)]*.14
x=np.tanh(1.28*x)
x[-3000:]*=np.linspace(1,0,3000)
wavfile.write(str(Path('assets')/'arsenal-chime.wav'),sr,(x/max(abs(x))*15400).astype('<i2'))
