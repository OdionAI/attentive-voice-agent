"""macOS offline diagnostic only. No recordings, names or embeddings saved."""
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
from agent import voice_auth as va, wema_voiceprint as engine

# Apple AVSpeechSynthesisVoice.gender for these English synthetic presets.
voices = ["Daniel", "Rishi", "Fred", "Moira", "Samantha", "Tessa", "Karen"]
labels = np.array([1, 1, 1, 2, 2, 2, 2])
phrases = ["My voice is my password."] * 3 + [
    "Please tell me when I opened my account.",
    "Could you check the balance on my account today?",
    "I would like to know my account number please.",
]
rates = [145, 170, 195, 160, 185, 150]


def audio(path, phone):
    filters = "aresample=8000,highpass=f=300,lowpass=f=3400,aresample=16000" if phone else "aresample=16000"
    data = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", str(path),
                                    "-af", filters, "-ac", "1", "-f", "f32le", "-"])
    return np.frombuffer(data, dtype="<f4")


def run():
    print("model", engine.model_tag())
    vectors = {}
    with TemporaryDirectory() as root:
        for i, voice in enumerate(voices):
            for j, phrase in enumerate(phrases):
                path = Path(root) / f"{i}-{j}.aiff"
                subprocess.run(["say", "-v", voice, "-r", str(rates[j]), "-o", str(path), phrase], check=True)
                for phone in (False, True):
                    clip = audio(path, phone)
                    if not phone:
                        clean_size = clip.size
                    else:
                        assert abs(clip.size - clean_size) <= 4
                    if va.speech_quality(clip, 16000)["usable"]:
                        v = engine.embed(clip)
                        vectors[i, j, phone] = v / np.linalg.norm(v)
    print("usable", len(vectors), "of", len(voices)*12)
    for enrollment, phone in [(False, False), (False, True), (True, True)]:
        genuine, impostor, results = [], [], []
        for (i, j, mode), v in vectors.items():
            if j < 3 or mode != phone:
                continue
            groups = {1: [], 2: []}
            for k, label in enumerate(labels):
                refs = [vectors[k, n, enrollment] for n in range(3) if (k,n,enrollment) in vectors]
                if len(refs) != 3:
                    continue
                score = max(float(v @ ref) for ref in refs)
                if i == k:
                    genuine.append(score)
                else:
                    impostor.append(score)
                    groups[label].extend(refs)
            # Compare with class centroids excluding all recordings of the test voice.
            def similarity(label):
                mean = np.mean(groups[label], axis=0)
                return float(v @ mean / np.linalg.norm(mean))
            results.append((labels[i], max(groups, key=similarity)))
        print("bandlimited enrollment/test", enrollment, phone)
        print("complete profiles",sum(all((k,n,enrollment) in vectors for n in range(3)) for k in range(len(voices))))
        print("genuine range", min(genuine),max(genuine),"highest impostor",max(impostor))
        for threshold in (.55, .65, .72):
            print(threshold, "false accepts", sum(x>=threshold for x in impostor), len(impostor),
                  "false rejects", sum(x<threshold for x in genuine), len(genuine))
        print("preset labels (rows true, columns predicted)", [[results.count((a,b)) for b in (1,2)] for a in (1,2)])


if __name__ == "__main__":
    run()
