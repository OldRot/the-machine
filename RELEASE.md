# THE MACHINE Release Checklist

Her faz/sürüm için:
- [ ] `py -3.15 -m py_compile machine_node.py` PASS
- [ ] Sürüm numarası güncel (`machine_node.py` VERSION)
- [ ] `rules.json` / `admin_template.json` dist içine kopyalandı
- [ ] PyInstaller build tamamlandı (dist/TheMachine/TheMachine.exe)
- [ ] Smoke: exe açılıyor, `/api/health` dönüyor, telemetri paneli yükleniyor
- [ ] Kritik kanıt: ilgili fazın PASS senaryosu/log'u kaydedildi
- [ ] `git status` temiz (sadece istenen dosyalar commitlendi)
- [ ] Commit + push (`main`)
- [ ] GitHub release/tag (notlar: değişiklik + kanıt + bilinen sınırlar)
- [ ] Site kartı/açıklama güncel (gerekliyse)
- [ ] Sırlar/tokenlar repoda ve raporda yok
