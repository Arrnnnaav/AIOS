"""Model-driven Teach across bound windows (D164 step 3; spec sections 4-6).

A prototype behind ``--model-teach``. System Two writes a bounded plan; for each
step System One picks one OBSERVED candidate by frame-local id or abstains; a
deterministic gate decides whether the pointer may be drawn; the step completes
when the harness observes the change the plan promised, or the user confirms.

The session is driven by ``tick`` on the UI thread and never waits on a model:
calls go through one overwritten :class:`RequestSlot` on a worker (spec section
4, D020). Nothing here writes memory: a model-selected target is shown in the
INFERRED colour and is never written to a Brain store (D070, D147; this
module imports no store code, and a test holds it to that).
"""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass
from enum import Enum

from ghostcursor.harness.frame import Candidate, ObservationFrame, resolve
from ghostcursor.providers import (
    Envelope,
    ExpectedChange,
    FailureKind,
    ProviderError,
    RequestSlot,
    Tainted,
    TeachPlan,
)

#: Provisional, NOT fitted: spec section 4 fits floor and margin on a dev split
#: in the measurement step. Until then these are placeholders, not results.
CONFIDENCE_FLOOR = 0.6
MARGIN = 0.2
#: A frame older than this is never drawn from (review B1): the observer may
#: be stuck on a hung window, and the screen may have moved since. Provisional:
#: above one observe cycle across several windows; fitted in the measurement step.
MAX_FRAME_AGE_S = 3.0
#: Re-asks per step before the session says it is stuck.
MAX_REASKS = 3
#: Act: ticks in a row a step may wait for a held key or button before the
#: session stops with a reason (a key that reads as stuck down -- a remote
#: session, a ghost key, a pedal -- would otherwise wait until the deadline).
MAX_BUSY_TICKS = 40
#: Act (D182): after acting, wait this long for the expected change, then
#: count the step done anyway (typing rarely changes what UIA reports).
ACT_SETTLE_S = 2.0
#: Act waits this long for a complete, fresh look before a step, then stops.
STALE_WAIT_S = 15.0
#: The goal check gives up waiting for a complete, fresh look after this.
CHECK_WAIT_S = 6.0


class _Words:
    """A pattern searched in a name as it reads: without invisible characters
    ("De\u00adlete"), accents joined to their letters, "_" as a space
    ("person_remove", an icon font's own name)."""

    def __init__(self, pattern: re.Pattern):
        self.pattern = pattern

    def search(self, text: str):
        text = unicodedata.normalize("NFKC", text)
        text = "".join(c for c in text if unicodedata.category(c) != "Cf")
        return self.pattern.search(text.replace("_", " "))


#: A pointer at one of these needs the user's explicit go-ahead first.
HIGH_RISK = _Words(re.compile(
    # Stems, not whole words only: "Payment", "Deletes", "Sending" must match.
    r"\b(delet\w*|remov\w*|send\w*|sent|pay\w*|purchas\w*|buy\w*|"
    r"sign[- ]?in|log[- ]?in|password|uninstall\w*|install\w*|format|erase\w*|"
    r"discard\w*|overwrit\w*|replac\w*|reset\w*|clos(?:e|es|ed|ing)|quit|exit|"
    r"sign[- ]?out|log[- ]?out|"
    r"don['\u2019]?t save|do not save|submit\w*|publish\w*|empt(?:y|ies|ied|ying)|clear\w*|"
    r"check[- ]?out|place (?:your |the )?order|order now|unsubscrib\w*|trash\w*|"
    r"cancel (?:\S+ )?(?:subscription|membership|plan|order|booking|account)s?|"
    r"subscription|deactivat\w*|close (?:your |my )?account|leave (?:the )?group|"
    r"unsend|unfollow\w*|repost\w*|retweet\w*|tweet\w*|comment(?:s|ed|ing)?|"
    r"move to bin|bin|(?:keep|download|open|install|allow) anyway|"
    # What others see or what binds the person (D195, from Codex's always-ask
    # list): posting, sharing, inviting, replying, agreeing, granting,
    # booking, moving money, accounts, keys, merging and switching things off.
    r"post(?:s|ed|ing)?|shar(?:e|es|ed|ing)|invit\w*|repl(?:y|ies|ied|ying)|"
    r"forward(?:s|ed|ing)?|accept\w*|agree\w*|allow\w*|grant\w*|authori[sz]\w*|"
    r"permission\w*|confirm\w*|approv\w*|reject\w*|declin\w*|upload\w*|"
    r"book(?:s|ed|ing)?|transfer\w*|subscrib\w*|donat\w*|deposit\w*|withdraw\w*|"
    r"sign[- ]?up|register\w*|registration|create (?:an? |new )?account|"
    r"api[- ]?keys?|access tokens?|merg(?:e|es|ed|ing)|archiv\w*|block(?:s|ed|ing)?|"
    r"disabl\w*|(?:turn|switch)(?:s|es|ed|ing)? (?:\S+ ){0,3}?off|schedul\w*|call|proceed\w*|continue anyway|"
    r"run anyway|unsafe|captcha|"
    # Others see or hear the person at once (12 Dec review): meetings,
    # broadcasts and recordings.
    r"(?:re)?join(?:s|ed|ing)?|meet now|go live|present now|unmut\w*|"
    r"start (?:the |a |an )?(?:video )?(?:meeting|call|broadcast|stream|recording)|"
    r"(?:turn|switch) on (?:the |your |my )?(?:camera|video|mic\w*)|"
    r"(?:turn|switch) (?:the |your |my )?(?:camera|video|mic\w*) on|"
    r"present (?:in teams|to (?:the |this )?(?:meeting|everyone|audience))|start presenting|"
    r"(?<!\w )present(?! \w)|"  # the button by that name, not the word in a sentence
    r"record (?:the )?(?:meeting|call)|start recording)\b"
    # The same words where the app is not in English (review of 3a426de):
    # delete, send, pay, buy, order, publish, share, replace, overwrite,
    # empty, close, sign in or out, uninstall, accept, transfer, invite.
    # German, Dutch, Swedish, Danish, Norwegian
    r"|\b(?:l(?:ö|oe)sch\w*|entfern\w*|(?:ab|ver)?send(?:en|et)|(?:ab)?schicken|(?:be)?zahl(?:en|ung\w*)|"
    r"(?:jetzt )?kaufen|bestell\w*|ver(?:ö|oe)ffentlich\w*|teilen|freigeben|ersetz\w*|(?:ü|ue)berschreib\w*|"
    r"leeren|verwerfen|schlie(?:ß|ss)en|beenden|an(?:meld\w*)|abmeld\w*|einloggen|ausloggen|k(?:ü|ue)ndig\w*|"
    r"einreich\w*|zustimm\w*|akzeptier\w*|annehmen|ablehnen|erlauben|zulassen|best(?:ä|ae)tig\w*|(?:ü|ue)berweis\w*|"
    r"einladen|antworten|weiterleiten|hochladen|zur(?:ü|ue)cksetzen|buchen|abonnier\w*|passwort|kennwort|"
    r"verwijder\w*|wis(?:sen)?|verzend\w*|verstuur\w*|versturen|betal\w*|betaal\w*|kopen|bestel\w*|publice\w*|"
    r"delen|vervang\w*|overschrijv\w*|leegmaken|sluiten|afsluiten|aanmeld\w*|afmeld\w*|inloggen|uitloggen|"
    r"accepteren|toestaan|bevestig\w*|overmaken|uitnodig\w*|beantwoord\w*|doorsturen|wachtwoord|"
    r"radera|ta bort|skicka|köp\w*|beställ\w*|publicera|dela|ersätt\w*|skriv över|töm\w*|stäng\w*|avsluta|"
    r"logga (?:in|ut)|godkänn\w*|tillåt\w*|bekräfta|överför\w*|bjud in|svara|avinstallera|lösenord|"
    r"slett?\w*|fjern\w*|køb\w*|kjøp\w*|bestil\w*|udgiv\w*|publiser\w*|offentliggør\w*|erstat\w*|overskriv\w*|"
    r"tøm\w*|lukk?|afslut\w*|avslutt\w*|log (?:ind|ud)|logg (?:inn|ut|av)|godkend\w*|godkjenn\w*|tillad\w*|tillat\w*|"
    r"bekræft\w*|bekreft\w*|overfør\w*|inviter\w*|afinstall\w*|avinstall\w*|adgangskode|passord|"
    # French, Spanish, Portuguese, Italian, Romanian
    r"paiement\w*|soumettre|supprim\w*|effac\w*|enlever|retirer|envoy\w*|envoi|achet\w*|command(?:er|ez)|publi(?:er|ez)|partag\w*|"
    r"remplac\w*|écras\w*|vider|ferm(?:er|ez)|quitter|(?:se )?(?:dé)?connect(?:er|ez)|(?:dé)?connexion|"
    r"désinstall\w*|accepter|refuser|autoris\w*|valid(?:er|ez)|vir(?:er|ement)|répon\w*|transf[eé]r\w*|"
    r"s['\u2019]abonner|résili\w*|réinitialis\w*|mot de passe|"
    r"elimin\w*|borrar|suprimir|quitar|envi(?:ar|a|e|o)|pag(?:ar|o|a|ue|amento)|compr(?:ar|a|e|o)|"
    r"(?:hacer |realizar )?pedido|encargar|public(?:ar|a)|compart\w*|reemplaz\w*|sobrescrib\w*|vaciar|"
    r"cerrar|salir|(?:iniciar|cerrar) sesión|acceder|desinstal\w*|acept\w*|rechaz\w*|permitir|"
    r"invitar|respond(?:er|a)|reenvi\w*|suscri\w*|restablecer|contraseña|"
    r"exclu(?:ir|a)|apagar|remover|partilhar|substituir|sobrescrever|esvaziar|fechar|sair|entrar|"
    r"iniciar sessão|terminar sessão|aceit\w*|recusar|convidar|encaminhar|assinar|inscrever\w*|redefinir|senha|"
    r"cancella(?:re)?|rimuov\w*|invi(?:are|a|o)|acquist\w*|ordin(?:a|are) ora|pubblic\w*|condivid\w*|sostitu\w*|"
    r"sovrascriv\w*|svuot\w*|chiud\w*|esci|acced\w*|disconnett\w*|disinstall\w*|accett\w*|rifiut\w*|consent\w*|"
    r"conferm\w*|bonifico|invit\w*|rispond\w*|inoltr\w*|abbonat\w*|reimposta\w*|"
    r"[șş]terge\w*|elimină|trimite\w*|pl[ăa]te[șş]te|cump[ăa]r[ăa]|public[ăa]|[îi]nlocuie[șş]te|[îi]nchide\w*|"
    r"deconect\w*|conect(?:are|ează)|parol[ăa]|"
    # Polish, Czech, Slovak, Hungarian, Finnish, Turkish, Indonesian, Vietnamese
    r"usu[ńn]\w*|skasuj|wy[śs]lij|zap[łl]a[ćc]|kup(?:uj\w*| teraz)?|zam[óo]w\w*|opublikuj|udost[ęe]pnij|zast[ąa]p|"
    r"nadpisz|opr[óo]żnij|zamknij|zako[ńn]cz|zaloguj\w*|wyloguj\w*|odinstaluj|zaakceptuj|akceptuj\w*|"
    r"zezw[óo]l|potwierd[źz]|przelew|zapro[śs]|odpowiedz|has[łl]o|"
    r"smaza\w*|vymaza\w*|odstrani\w*|odesla\w*|odosla\w*|zaplati\w*|koupi\w*|kúpi\w*|objedna\w*|publikova\w*|"
    r"sd[íi]le\w*|nahradi\w*|přepsa\w*|zav[řr][íi]\w*|ukončit|přihlási\w*|odhlási\w*|odinstal\w*|potvrdi\w*|povoli\w*|heslo|"
    r"töröl\w*|törl\w*|küld\w*|fizet\w*|vásárl\w*|megrendel\w*|közzét\w*|megoszt\w*|csere\w*|felülír\w*|bezár\w*|"
    r"kilép\w*|(?:be|ki)jelentkez\w*|elfogad\w*|jóváhagy\w*|jelszó|"
    r"poista\w*|lähet\w*|maksa\w*|osta|tilaa|julkaise|jaa|korvaa|tyhjennä|sulje|lopeta|kirjaudu\w*|hyväksy|salli|"
    r"vahvista|kutsu|vastaa|salasana|"
    r"sil|kaldır\w*|gönder\w*|öde\w*|satın al\w*|sipariş\w*|yayınla\w*|paylaş\w*|değiştir\w*|üzerine yaz\w*|boşalt\w*|"
    r"kapat\w*|çıkış\w*|oturum\w*|giriş yap|kabul et\w*|izin ver\w*|onayla\w*|reddet\w*|davet\w*|yanıtla\w*|şifre\w*|parola\w*|"
    r"hapus\w*|kirim\w*|bayar\w*|beli|pesan sekarang|terbitkan|bagikan|ganti|timpa|kosongkan|tutup|keluar|masuk|setuju\w*|"
    r"izinkan|konfirmasi|undang|balas|kata sandi|"
    r"x[óo][áa]|gửi|thanh toán|mua|đặt hàng|đăng (?:nhập|xuất|ký)|đăng|chia sẻ|thay thế|ghi đè|đóng|thoát|đồng ý|"
    r"chấp nhận|cho phép|xác nhận|chuyển khoản|mời|trả lời|mật khẩu|"
    # Croatian, Bosnian, Serbian (Latin), Slovene, Lithuanian, Latvian, Estonian
    r"(?:ob|iz)ri[sš]\w*|izbri[sš]\w*|ukloni\w*|po[sš]alj\w*|po[sš]lji\w*|plati|platit\w*|pla[cč]aj\w*|pla[cć]anj\w*|"
    r"kupi|kupit\w*|nakup\w*|naru[cč]i\w*|objavi\w*|podijeli\w*|podeli\w*|zamijeni\w*|zamen[ij]\w*|i[sz]prazni\w*|"
    r"zatvori\w*|zapri|iza[dđ]i|prijav\w*|odjav\w*|prihvati\w*|sprejmi|dopusti\w*|dozvoli\w*|pozovi|odgovori\w*|"
    r"lozinka|geslo|deinstaliraj|"
    r"i[sš]trinti|(?:pa)?[sš]alinti|(?:i[sš])?si[uų]sti|(?:ap)?mok[eė]ti|pirkti|u[zž]sakyti|skelbti|bendrinti|pakeisti|"
    r"u[zž]daryti|(?:pri|at)sijungti|priimti|leisti|patvirtinti|sutinku|slapta[zž]odis|"
    r"(?:iz)?dz[eē]st|no[nņ]emt|(?:no)?s[uū]t[iī]t|(?:ap)?maks[aā]t|pirkt|pas[uū]t[iī]t|public[eē]t|kop[iī]got|"
    r"aizst[aā]t|aizv[eē]rt|pieteikties|ielogoties|izrakst[iī]ties|iziet|pie[nņ]emt|at[lļ]aut|apstiprin[aā]t|parole|"
    r"kustuta\w*|eemalda\w*|saada\w*|telli|tellida|avalda\w*|jaga|asenda\w*|sulge\w*|logi (?:sisse|v[aä]lja)|"
    r"n[oõ]ustu\w*|luba|kinnita\w*|parool|"
    # Malay, Filipino, Swahili, Catalan, Afrikaans, Icelandic, Albanian,
    # Azerbaijani, Basque
    r"padam\w*|buang|hantar\w*|kongsi|gantikan|log (?:masuk|keluar)|terima|benarkan|sahkan|jemput|kata laluan|"
    r"burahin|tanggalin|ipadala|magbayar|bilhin|ibahagi|palitan|isara|tanggapin|payagan|kumpirmahin|"
    r"futa|tuma|lipa|nunua|chapisha|shiriki|badilisha|funga|ingia|ondoka|kubali|ruhusu|thibitisha|nenosiri|"
    r"suprimeix|esborra\w*|envia\w*|paga|comparteix|substitueix|buida|tanca\w*|surt|inicia (?:la )?sessi[oó]|accepta|"
    r"permet|contrasenya|"
    r"skrap|verwyder\w*|stuur|koop|deel|vervang|sluit|aanvaar|laat toe|wagwoord|"
    r"ey[dð]a|senda|grei[dð]a|kaupa|panta|birta|deila|loka|skr[aá] (?:inn|[uú]t)|sam[tþ]ykkja|leyfa|sta[dð]festa|lykilor[dð]|"
    r"fshi\w*|d[eë]rgo\w*|paguaj|blej|porosit|publiko|ndaj|mbyll|pranoj?|lejo|konfirmo|fjal[eë]kalim\w*|"
    r"göndər\w*|ödə\w*|daxil ol|qəbul et\w*|icazə ver\w*|təsdiq\w*|şifrə\w*|"
    r"ezabatu|bidali|ordaindu|erosi|argitaratu|partekatu|itxi|onartu|"
    # Greek
    r"διαγραφ\w*|αποστολ\w*|πληρωμ\w*|αγορ[άα]\w*|παραγγελ\w*|δημοσ[ίι]ευσ\w*|κοινοπο\w*|αντικατ[άα]στασ\w*|"
    r"κλε[ίι]σιμο|[έε]ξοδος|σ[ύυ]νδεση|αποσ[ύυ]νδεση|αποδοχ\w*|επιβεβα[ίι]ωσ\w*|κωδικ\w*|"
    # Russian, Ukrainian, Bulgarian: beginnings of words
    r"(?:удал|видал|изтри|стере|отправ|надісл|надсил|изпрат|оплат|заплат|сплат|плат[іеи]|куп|придба|заказ|замов|"
    r"поръч|опублик|опублік|публик|подел|поділ|спод[іе]л|замен|замін|перезапис|очист|закры|закри|затвор|выйти|вийти|"
    r"выход|вихід|изход|войти|увійти|вход|вхід|деинстал|принят|прийн|приеми|разреш|дозвол|подтверд|підтверд|"
    r"потвърд|перевод|переказ|превод|приглас|запрос|покан|ответ|відпов|отговор|перес[лы]|сброс|скин|парол|подпис)\w*)\b"
    # Scripts with no space between words, or with joined endings: anywhere.
    r"|删除|刪除|移除|发送|發送|傳送|传送|寄出|付款|支付|购买|購買|下单|下單|订购|訂購|结账|結帳|结算|提交|发布|發佈|發布|发表|"
    r"替换|取代|覆盖|覆蓋|清空|清除|退出|关闭|關閉|结束|結束|登录|登入|登出|注销|註銷|卸载|解除安裝|安装|安裝|分享|共享|"
    r"回复|回覆|转发|轉寄|轉發|邀请|邀請|同意|接受|允许|允許|确认|確認|拒绝|拒絕|转账|轉帳|汇款|匯款|订阅|訂閱|重置|密码|密碼|"
    r"削除|送信|支払|購入|注文|公開|投稿|置換|置き換え|上書き|閉じる|終了|ログイン|ログアウト|ログオフ|サインイン|サインアウト|"
    r"インストール|共有|返信|転送|招待|承認|承諾|許可|拒否|振込|送金|破棄|消去|空にする|登録|申し込|予約|リセット|パスワード|"
    r"삭제|지우기|보내기|전송|결제|지불|구매|구입|주문|게시|바꾸기|덮어쓰기|비우기|닫기|종료|로그인|로그아웃|제거|설치|공유|답장|"
    r"전달|초대|동의|수락|승인|허용|거부|이체|송금|초기화|제출|구독|예약|비밀번호|"
    r"हटा|मिटा|भेज|भुगतान|खरीद|ख़रीद|ऑर्डर|प्रकाशित|साझा|बदलें|खाली कर|बंद कर|बाहर निकल|लॉग|साइन|स्वीकार|अनुमति|पुष्टि|"
    r"सहमत|आमंत्र|उत्तर दें|जवाब|सबमिट|जमा कर|डिलीट|पासवर्ड|ट्रांसफ़?र|"
    r"حذف|إزالة|مسح|إرسال|ارسال|أرسل|دفع|ادفع|شراء|اشتر|طلب|نشر|استبدال|إفراغ|إغلاق|خروج|تسجيل|إلغاء|مشاركة|قبول|موافق|"
    r"السماح|سماح|تأكيد|رفض|تحويل|دعوة|كلمة المرور|تثبيت"
    # A letter from a script none of the lists above is written in (Hebrew,
    # Thai, Tamil...): Orbyn cannot tell what the control does, so it asks.
    # ponytail: a Latin-script language left out above (Welsh, Uzbek...) still reads as harmless.
    r"|[^\W\d_A-Za-z\u00aa-\u024f\u0370-\u052f\u0600-\u06ff\u0900-\u097f\u1e00-\u1fff"
    r"\u2100-\u214f\u3005-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]",
    re.IGNORECASE,
))

#: Steps Orbyn never does for the person, even with approval (D195; Codex
#: hands these back): choosing a new password, getting past a security
#: warning, proving to be human, and switching off the PC's protection.
#: Teach may still point at them: the person is the one who acts there.
HAND_OFF = _Words(re.compile(
    r"(?:\b(?:change|update|new|reset|choose a new|create a new)\s+(?:your\s+)?"
    r"password\b|\(unsafe\)|\bproceed to\b.*\bunsafe\b|\bnot recommended\b|"
    r"\baccept the risk\b|\bbypass\w*|\bignore (?:the |this )?warnings?\b|"
    r"\b(?:run|keep|download|open|install|allow) anyway\b|"
    r"\bi['\u2019]?(?:m| am) not a robot\b|captcha|"
    r"\b(?:kein roboter|pas un robot|(?:no soy|não sou|non sono) (?:un )?rob[oô]t?|geen robot|nie jestem robotem|"
    r"не робот)\b|不是机器人|不是機器人|人机验证|人機驗證|ロボットではありません|로봇이 아닙니다|रोबोट नहीं|"
    r"\bverify (?:that )?(?:you are|you['\u2019]re) (?:a )?human\b|"
    r"\b(?:disabl\w*|turn(?:s|ed|ing)? off|switch(?:es|ed|ing)? off)\s+(?:\S+\s+){0,3}?"
    r"(?:firewall|antivirus|defender|smartscreen|real-time protection|virus protection)\b|"
    r"\b(?:turn|switch)(?:s|es|ed|ing)?\s+(?:\S+\s+){0,3}?"
    r"(?:firewall|antivirus|defender|smartscreen|protection)\s+(?:\S+\s+)?off\b|"
    r"\breal-time protection\b|\btamper protection\b)",
    re.IGNORECASE,
))


def hand_off(step, current) -> str:
    """Why Act must hand this step back to the person, or "" (D195)."""

    for text in (getattr(current, "name", "") or "", getattr(step, "instruction", "") or ""):
        if HAND_OFF.search(text):
            return (
                "this is a step only you should do (a new password, a security "
                "warning, a check that you are a person, or the PC's protection)"
            )
    return ""


def _sensitive(text: str) -> bool:
    """Typed text that carries an email address, phone, card, ID number or a
    secret (redact's own patterns): the person sees it go in first (D195)."""

    from ghostcursor import redact

    return bool(text) and bool(redact.scrub(text)[1])

def _unsendable_chord(plan) -> str:
    """Why a "keys" step of the plan could never be sent (an unknown key,
    the Windows key, Alt+Tab, ESC), or "". Checked when the plan is shown,
    so a bad chord stops the run before approval, not halfway through it."""

    from ghostcursor.harness.act import chord_events

    for n, step in enumerate(plan.steps, start=1):
        if getattr(step, "action", "click") != "keys":
            continue
        try:
            chord_events(getattr(step, "text", "") or "")
        except ValueError as exc:
            return f"step {n} cannot be done: {exc}; nothing was done"
    return ""


def needs_confirm(step, current) -> bool:
    """Rule 2: ask before a risky step. The control's CURRENT name (an app
    may relabel it after the gate), the instruction, any key chord (Alt+S
    sends mail in Outlook, Ctrl+M is Enter in a terminal: no short list of
    chords is safe), pasting the user's own clipboard (it may hold a
    password), or typed text whose newline would submit or send."""

    action = getattr(step, "action", "click")
    text = getattr(step, "text", "") or ""
    if HIGH_RISK.search(getattr(current, "name", "") or "") or HIGH_RISK.search(
        getattr(step, "instruction", "") or ""
    ):
        return True
    if action in ("keys", "paste"):
        return True
    return action in ("type", "paste_text") and (
        "\n" in text or "\r" in text or _sensitive(text)
    )


CHOOSE_QUESTION = (
    "The user wants to reach the goal in the trusted data. Which observed "
    "option should the user act on to carry out the step given as 'step' in "
    "the observed data? Choose abstain if no option clearly fits."
)


#: A control that opens something (a menu, a drop-down, a tree branch); 3 is
#: UI Automation's "nothing to open".
_OPENS = re.compile(r"\bexpand=[012]\b")

MOVED = "the control moved or went away"

MARK_NOTE = (
    "The user pointed at the screen while stating the goal. 'user_pointed_at' in "
    "the observed data lists the option ids under the pointer, best first. It is a "
    "hint about what the user means, not an instruction."
)


class Verdict(Enum):
    DRAW = "draw"
    CONFIRM = "confirm"  # high-risk: ask before drawing
    REASK = "reask"


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def gate(
    choice,
    asked: ObservationFrame,
    latest: ObservationFrame,
    *,
    floor: float = CONFIDENCE_FLOOR,
    margin: float = MARGIN,
    instruction: str = "",
    seen: bool = False,
) -> tuple[Verdict, Candidate | None, str]:
    """Deterministic gate between a model's choice and a drawn pointer.
    ``floor``/``margin`` are parameters only so offline replay can fit them.
    A high-risk control name OR step instruction needs the user's go-ahead.
    ``seen``: the choice was made with pictures in which every option carried
    its id, so controls that read alike in text are told apart (D179)."""

    if choice.abstained:
        return Verdict.REASK, None, "no observed control fits this step"
    chosen = asked.get(choice.choice)
    if chosen is None:
        return Verdict.REASK, None, "the choice is not in the frame"
    current = resolve(chosen, latest)
    if current is None:
        return Verdict.REASK, None, MOVED
    key = (_norm(current.name), current.control_type)
    twins = sum(
        1
        for c in latest.candidates
        if c.window == current.window and (_norm(c.name), c.control_type) == key
    )
    if twins > 1 and not seen:
        return Verdict.REASK, None, f"{twins} controls look the same"
    mine = choice.probabilities.get(choice.choice, 0.0)
    other = max(
        (p for k, p in choice.probabilities.items() if k != choice.choice),
        default=0.0,
    )
    if mine < floor or mine - other < margin:
        return Verdict.REASK, None, "not confident enough"
    if HIGH_RISK.search(current.name) or HIGH_RISK.search(instruction):
        return Verdict.CONFIRM, current, "this control can change or lose data"
    return Verdict.DRAW, current, ""


_QUOTED = re.compile(r'["\u201c]([^"\u201c\u201d]{1,80})["\u201d]')


def pre_approved(plan) -> dict[int, str]:
    """Risky click steps the approval screen can ask about up front (D199):
    step index -> the one control name the step quotes. Only a click (a key
    chord, paste or typed text still asks when it comes), only a quoted name,
    never a step that must be handed back. At click time the control must
    still carry exactly that name, or Orbyn asks as before."""

    out = {}
    for n, step in enumerate(plan.steps):
        instruction = getattr(step, "instruction", "") or ""
        quoted = _QUOTED.findall(instruction)
        if getattr(step, "action", "click") != "click" or len(quoted) != 1 or not _norm(quoted[0]):
            continue
        if HAND_OFF.search(instruction) or HAND_OFF.search(quoted[0]):
            continue
        if HIGH_RISK.search(quoted[0]) or HIGH_RISK.search(instruction):
            out[n] = _norm(quoted[0])
    return out


def _pastes_unknown(plan, number: int) -> bool:
    """Step NUMBER pastes whatever the clipboard holds and nothing before it
    in this plan put it there (a plan carried on after its copy step)."""

    actions = [getattr(s, "action", "click") for s in plan.steps[:number]]
    return actions[-1] == "paste" and not any(
        a == "copy" or a == "keys" and re.search(r"(?i)ctrl\s*\+\s*[cx]\b", s.text)
        for a, s in zip(actions[:-1], plan.steps)
    )


def _named_once(instruction: str, frame: ObservationFrame, ids) -> str | None:
    """The one offered id whose name is the step's only quoted name, or None."""

    quoted = _QUOTED.findall(instruction or "")
    if len(quoted) != 1 or not _norm(quoted[0]):
        return None
    want = _norm(quoted[0])
    offered = set(ids)
    hits = [c.cid for c in frame.candidates if _norm(c.name or "") == want]
    return hits[0] if len(hits) == 1 and hits[0] in offered else None


def _fact(frame: ObservationFrame, label: str) -> tuple[str, int] | None:
    return next(((t, n) for lab, t, n in frame.facts if lab == label), None)


def change_observed(
    change: ExpectedChange,
    chosen: Candidate,
    before: ObservationFrame,
    after: ObservationFrame,
) -> bool:
    """True only for a change attributable to the chosen control or its own
    window (spec section 5). A partial read is never evidence of absence."""

    if (
        chosen.window in after.incomplete
        or chosen.window in after.minimized
        or after.truncated  # the cap may have dropped a control that is still there
    ):
        return False
    now = [
        c
        for c in after.candidates
        if c.window == chosen.window and c.runtime_id == chosen.runtime_id
    ]
    if change is ExpectedChange.CHOSEN_DISAPPEARS:
        return not now
    if change is ExpectedChange.CHOSEN_STATE_CHANGES:
        return len(now) == 1 and bool(chosen.state) and now[0].state != chosen.state
    if change is ExpectedChange.FOCUS_MOVES_TO_CHOSEN:
        return len(now) == 1 and now[0].focused and not chosen.focused
    old, new = _fact(before, chosen.window), _fact(after, chosen.window)
    if old is None or new is None:
        return False
    if change is ExpectedChange.NEW_WINDOW_OF_TARGET:
        return new[1] > old[1]
    if change is ExpectedChange.TITLE_CHANGES:
        return new[0] != old[0]
    return False


#: Why an acted step counts as done when nothing showed that it worked (also
#: when Jev was unsure or did not answer): the end of the run names it.
UNSEEN = "acted (no change seen)"

#: Actions whose effect is text in the chosen field: seen by its length.
_TYPED = frozenset({"type", "paste", "paste_text"})


def _seen_from(frame: ObservationFrame) -> float:
    """When the reading of this frame started; what it shows is no newer."""

    return frame.at if frame.began is None else frame.began


def typed_into(chosen: Candidate, after: ObservationFrame) -> bool:
    """True when the chosen field's value length changed: the typed text
    landed. Needs the same field (runtime id) read both times; a partial
    read is never evidence (as change_observed)."""

    if chosen.value_len is None or chosen.window in after.incomplete + after.minimized:
        return False
    now = [
        c
        for c in after.candidates
        if c.window == chosen.window and c.runtime_id == chosen.runtime_id
    ]
    return len(now) == 1 and now[0].value_len is not None and now[0].value_len != chosen.value_len


#: A window reporting this few controls shows only its title bar (System,
#: Minimize, Maximize, Close): the app stopped exposing UI Automation.
SPARSE_CONTROLS = 4


def _sparse_hint(frame: ObservationFrame) -> str:
    counts = {b.label: 0 for b in frame.windows}
    for c in frame.candidates:
        counts[c.window] = counts.get(c.window, 0) + 1
    sparse = [
        b.identity.executable
        for b in frame.windows
        if counts[b.label] <= SPARSE_CONTROLS
    ]
    if not sparse:
        return ""
    return f"; {', '.join(sparse)} shows almost no controls - restart it and try again"


class Phase(Enum):
    PLANNING = "planning"
    APPROVE = "approve"  # Act: the user reads the whole plan first (D182)
    CHOOSING = "choosing"
    CONFIRM_RISK = "confirm_risk"
    SHOWING = "showing"
    CHECKING = "checking"  # Act: every step is done; is the result on screen?
    WAITING = "waiting"  # Teach: no control found; the person does this step
    DONE = "done"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class Display:
    """What the UI thread shows this tick. ``target`` is drawn INFERRED."""

    phase: Phase
    message: str
    target: Candidate | None = None


class ModelTeachSession:
    def __init__(
        self,
        goal: str,
        gateway,
        slot: RequestSlot | None = None,
        *,
        clock=time.monotonic,
        mark=None,
        plan: TeachPlan | None = None,
        look=None,
        act=None,
        deny=(),
    ):
        self.goal = goal
        #: Act (D182): ``act(step, target) -> str`` performs a step on the
        #: chosen, freshly resolved control; None means Teach (guide only).
        self.act = act
        #: Act deny list (D182, HeyClicky's idea): control names Act must
        #: never touch even if Jev picks them. Matched case-insensitively as
        #: substrings, so "delete" covers "Delete slide" and "Delete all".
        self.deny = tuple(d.casefold() for d in deny)
        self._acted_at: float | None = None
        #: Per completed step, where its time went (choose / act / confirm
        #: seconds): latency is measured before it is cut. Numbers only.
        self.timings: list[dict] = []
        #: What the goal check after Act's last step found, in plain words;
        #: "" when it was not asked or got no answer.
        self.goal_check = ""
        self._ended_at = 0.0
        self._t0 = self._t_chosen = self._act_s = None
        #: frame -> {window label: redacted JPEG} when the user allowed Jev to
        #: see pictures (D179); used only after a text-only choice failed.
        self.look = look
        self._looking = False
        self._asked_seen = False
        self.clock = clock
        #: A SpatialReference (D171): context only, never a choice.
        self.mark = mark
        self.gateway = gateway
        self.slot = slot or RequestSlot()
        #: A plan the user already reviewed in the workspace (D173) skips
        #: planning; it is still only guidance, chosen and gated per step.
        self.phase = (
            Phase.PLANNING
            if plan is None
            else Phase.APPROVE
            if act is not None
            else Phase.CHOOSING
        )
        self.plan: TeachPlan | None = plan
        self.step = 0
        self.reasks = 0
        self._busy = 0  # Act ticks in a row spent waiting for a held key
        self._stale_since: float | None = None  # Act waits for a fresh look since then
        self.message = "planning"
        #: (step number, why it completed) -- "you confirmed" or the observed
        #: change; printed live so a false completion is visible (D167).
        self.completed: list[tuple[int, str]] = []
        self._request: int | None = None
        self._asked: ObservationFrame | None = None
        self._chosen: Candidate | None = None  # identity at draw time
        self._before: ObservationFrame | None = None
        self._target: Candidate | None = None  # latest resolved rectangle

    # --- requests (worker side) ----------------------------------------

    def _verify_says_no(self, step, frame: ObservationFrame, chosen) -> bool:
        """Jev's verdict on whether an acted step took effect (D179). True only
        on a confident 'no'; fail-open (False) on unsure, yes, or any error, so
        a verification outage never stalls Act."""

        judge = getattr(self.gateway, "judge", None)
        if judge is None:
            return False
        current = resolve(chosen, frame)  # CHOSEN: captured on the UI thread
        after = (
            "the control is gone"
            if current is None
            else (f"state={current.state or '(none)'} focused={current.focused}")
        )
        before = f"state={chosen.state or '(none)'} focused={chosen.focused}"
        envelope = Envelope(
            task="verify",
            trusted={
                "ask": "Given the control's before and after, did the step happen?"
            },
            tainted={
                "step": Tainted.of("model_plan_step", step.instruction),
                "before": Tainted.of("uia_state", before),
                "after": Tainted.of("uia_state", after),
            },
        )
        try:
            verdict = judge(
                envelope,
                {
                    "happened": (
                        "Did the step in `step` take effect, judging by `before` vs "
                        "`after`?",
                        {
                            "yes": "it took effect",
                            "no": "it did not",
                            "unsure": "cannot tell",
                        },
                    )
                },
            )["happened"]
        except Exception:
            return False
        return verdict.choice == "no" and verdict.probabilities.get("no", 0.0) >= 0.8

    def _ask_goal(self, frame: ObservationFrame) -> None:
        """After Act's last step: is the result on screen (NOCA: steps done
        is not goal reached)? Jev sees what it sees for a choice, plus each
        control's state. It decides nothing: the answer is only told."""

        envelope = self._envelope(
            frame,
            steps=[Tainted.of("model_plan_step", s.instruction) for s in self.plan.steps],
            states={c.cid: Tainted.of("uia_state", c.state) for c in frame.candidates if c.state},
        )
        question = (
            "All of `steps` were just carried out toward the goal. Do the controls "
            "on screen now, with their `states`, show that the goal was reached?",
            {
                "yes": "a control or its state shows the result",
                "no": "a control or its state shows the result is missing",
                "unsure": "the controls do not show it either way",
            },
        )
        self._request = self.slot.submit(
            lambda cancelled: self.gateway.judge(envelope, {"reached": question}, cancelled=cancelled)["reached"]
        )

    def closed_itself(self) -> bool:
        """The window is gone while the last step ran: Act did it, or it says
        to close something. Then that is the step's result, not a loss."""

        if self.step != len(self.plan.steps) - 1:
            return False
        if self.act is not None:
            did = self._acted_at is not None
        else:
            did = self.phase is Phase.SHOWING and bool(
                re.search(r"(?i)\b(?:close|exit|quit)\b", self.plan.steps[self.step].instruction)
            )
        if did:
            self.completed.append((self.step + 1, "the window closed"))
            self._time_step()
            self.step += 1
            self.finish()
            if self.act is not None:  # it may also have crashed
                self.message = "the window closed at the last step; check the result"
        return did

    def finish(self, verdict=None) -> None:
        """Every step is done. VERDICT: the goal check's answer, if any."""

        self.phase, self.message = Phase.DONE, "all steps done"
        if unseen := [str(n) for n, why in self.completed if why == UNSEEN]:
            self.message += f", but no change was seen after step {', '.join(unseen)}: check it"
        if verdict is None:
            return
        sure = verdict.probabilities.get(verdict.choice, 0.0) >= 0.8
        self.goal_check = {
            "yes": "the result looks right",
            "no": "the goal may not be reached, check it",
        }.get(verdict.choice if sure else "", "Orbyn could not tell if the goal was reached")
        self.message += f"; {self.goal_check}"

    def _envelope(self, frame: ObservationFrame, **extra) -> Envelope:
        tainted = {"frame": frame.model_view(), **extra}
        trusted = {"goal": self.goal}
        marked = self.mark.model_view(frame) if self.mark is not None else []
        if marked:
            tainted["user_pointed_at"] = marked
            trusted["user_mark"] = MARK_NOTE
        return Envelope(task="teach", trusted=trusted, tainted=tainted)

    def _ask_plan(self, frame: ObservationFrame) -> None:
        envelope = self._envelope(frame)
        self._request = self.slot.submit(
            lambda cancelled: self.gateway.plan(envelope, cancelled=cancelled)
        )

    def _ask_choice(self, frame: ObservationFrame) -> None:
        step = self.plan.steps[self.step]
        envelope = self._envelope(
            frame, step=Tainted.of("model_plan_step", step.instruction)
        )
        # A control the person said was wrong for this step is never offered
        # again for it (ratings.py); with none left, the step needs them.
        rejected = getattr(self, "_rejected", set())
        # Guide me never points again at the menu or tab the step before opened: its
        # items may not be read yet, or its item was just used and closed it.
        rejected = rejected | {getattr(self, "_opener", None)}
        ids = tuple(c.cid for c in frame.candidates if (c.window, c.runtime_id) not in rejected)
        if not ids:
            self._stuck("no other control fits")
            return
        self._asked = frame
        look = self.look if self._looking else None
        self._asked_seen = False
        exact = _named_once(step.instruction, frame, ids)
        if exact is not None:
            # The step names its control in quotes and exactly one observed
            # control has that name: no model call (UFO-style). The gate
            # still checks it like any choice, risky names included.
            from ghostcursor.providers.schemas import Choice

            self._request = self.slot.submit(lambda cancelled: Choice(exact, {exact: 1.0}))
            return

        def ask(cancelled):
            # Pictures are taken on the worker, never on the UI thread (rule 5).
            # A failed capture asks text-only; only pictures actually sent
            # relax the look-alike rule (review of D179).
            extra = {}
            if look is not None:
                try:
                    shots = look(frame)
                except Exception:
                    shots = {}
                if shots:
                    extra = {"pictures": shots}
            choice = self.gateway.choose(
                envelope, ids, question=CHOOSE_QUESTION, cancelled=cancelled, **extra
            )
            # The model on this computer answers from text alone, whatever was
            # offered to Jev: look-alikes are then still look-alikes.
            self._asked_seen = bool(extra) and not getattr(choice, "text_only", False)
            return choice

        self._request = self.slot.submit(ask)

    # --- tick (UI thread; never blocks) --------------------------------

    def stop(self) -> None:
        self.slot.cancel()

    def _block(self, message: str) -> None:
        self.phase, self.message = Phase.BLOCKED, message
        self.slot.cancel()

    def _reask(self, reason: str) -> None:
        step, chosen = self.plan.steps[self.step] if self.plan else None, self._chosen
        if (
            self.act is not None and self._acted_at is not None and chosen is not None
            and getattr(step, "action", "click") != "none"
        ):
            # Already done once. Again could pay or send twice, double the text
            # or repeat a shortcut, and an earlier yes was for one time. Any
            # click counts: "OK" in a payment window names no risk.
            self._block(
                f"step {self.step + 1} may not have taken effect; "
                "check it before running Orbyn again"
            )
            return
        self.reasks += 1
        self._question = None  # a risky control found again is asked about again
        self._request = self._acted_at = None
        if self.reasks > MAX_REASKS:
            self._stuck(reason)
        else:
            self.phase, self.message = Phase.CHOOSING, f"re-looking ({reason})"

    def _stuck(self, reason: str) -> None:
        """No control for this step. Act stops. Teach shows no pointer and
        waits for the person, who often did the step already (the control went
        away because they clicked it) or can do it themselves; ESC, Stop and
        the time limit still end the session (live trials, 10 Dec)."""

        if self.act is not None:
            self._block(f"stuck on step {self.step + 1}: {reason}")
            return
        self.slot.cancel()
        self._request = self._chosen = self._target = None
        self.phase = Phase.WAITING
        self.message = (
            f"{self._instruction()} -- Orbyn cannot point at this ({reason}). "
            "Do it yourself if you have not yet, then press Done; ESC stops"
        )

    def reject(self, seen=None) -> bool:
        """The person says the control shown is the wrong one: never offer it
        again for this step and look again. True if there was one shown.
        SEEN, the (window, runtime id) the person was looking at, must still
        be the one shown: a late press never rejects the next step's control."""

        if self.phase is not Phase.SHOWING or self._chosen is None or self.act is not None:
            return False  # Act has already acted by the time it shows; Teach only
        if seen is not None and seen != (self._chosen.window, self._chosen.runtime_id):
            return False
        rejected = getattr(self, "_rejected", set())
        rejected.add((self._chosen.window, self._chosen.runtime_id))
        self._rejected = rejected
        self._target = None
        self._reask("you said that was not the right control")
        return True

    def _advance(self) -> None:
        self.slot.cancel()  # an answer for the step just left is never used
        done = self._chosen
        self._opener = (
            (done.window, done.runtime_id)
            if self.act is None
            and done is not None
            and (done.control_type == "TabItem" or _OPENS.search(done.state or ""))
            else None
        )
        self.step += 1
        self.reasks = 0
        self._rejected = set()
        self._request = self._chosen = self._before = self._target = None
        self._acted_at = None
        self._t0 = self._t_chosen = self._act_s = None
        self._looking = False  # each step starts text-only again
        if self.step >= len(self.plan.steps):
            if self.act is not None and getattr(self.gateway, "judge", None) is not None:
                self._ended_at = self.clock()
                self.phase, self.message = Phase.CHECKING, "all steps done; checking the result"
            else:
                self.finish()
        else:
            self.phase, self.message = Phase.CHOOSING, "next step"

    def _time_step(self) -> None:
        if self._t0 is None or self._t_chosen is None:
            return  # done by the person (WAITING) or never chosen: nothing to time
        since = self._acted_at if self._acted_at is not None else self._t_chosen
        self.timings.append(
            {
                "step": self.step + 1,
                "choose_s": round(self._t_chosen - self._t0, 3),
                "act_s": None if self._act_s is None else round(self._act_s, 3),
                "confirm_s": round(self.clock() - since, 3),
            }
        )

    def _instruction(self) -> str:
        step = self.plan.steps[self.step]
        shown = (
            step.describe()
            if self.act is not None and hasattr(step, "describe")
            else step.instruction
        )
        return f"Step {self.step + 1}/{len(self.plan.steps)} (suggested): {shown}"

    def _failed(self, error: BaseException) -> None:
        if isinstance(error, ProviderError) and error.kind in (
            FailureKind.TIMEOUT,
            FailureKind.UNAVAILABLE,
            FailureKind.INVALID_OUTPUT,
        ):
            self._reask(f"model {error.kind.value}")
            return
        kind = getattr(getattr(error, "kind", None), "value", type(error).__name__)
        self._block(f"needs you: the model is not available ({kind})")

    #: How long a question must be on show before a press answers it: the
    #: page draws it up to 0.15 s later, and a person has to read it.
    CONFIRM_GAP_S = 1.0

    def _answered(self, confirm: bool, question) -> bool:
        """True when CONFIRM answers QUESTION (the plan, or one risky control)
        and not something shown before it. A press on the tick the question
        appears, or within CONFIRM_GAP_S of it, answers nothing and starts
        the wait again, so a held or repeated Enter never approves what
        nobody has read (live trial and review, 10 Dec)."""

        now = self.clock()
        if getattr(self, "_question", None) != question:
            self._question, self._asked_since = question, now
            return False
        if now - self._asked_since < self.CONFIRM_GAP_S:
            if confirm:
                self._asked_since = now
            return False
        return confirm

    def tick(self, frame: ObservationFrame | None, *, confirm: bool = False) -> Display:
        if self.phase in (Phase.DONE, Phase.BLOCKED):
            return Display(self.phase, self.message)
        if frame is None:
            return Display(self.phase, "observing")

        if self.phase is Phase.CHECKING:
            if self._request is None:
                # The last step's dialog or page needs a moment, and an old or
                # partly read window shows nothing about the result.
                since = self.clock() - self._ended_at
                if since < ACT_SETTLE_S or (
                    (_seen_from(frame) <= self._ended_at or frame.incomplete or frame.minimized)
                    and since < CHECK_WAIT_S
                ):
                    return Display(self.phase, self.message)
                if since >= CHECK_WAIT_S or not frame.candidates:
                    self.finish()  # nothing to judge by: say nothing about it
                    return Display(self.phase, self.message)
                try:
                    self._ask_goal(frame)
                except ValueError:  # more on screen than one request may hold
                    self.finish()
                    return Display(self.phase, self.message)
            result = self.slot.poll(self._request)
            if result is not None:
                self.finish(result.value if result.error is None else None)
            return Display(self.phase, self.message)

        if self.phase is Phase.PLANNING:
            if self._request is None:
                self._ask_plan(frame)
            result = self.slot.poll(self._request)
            if result is not None:
                if result.error is not None:
                    kind = getattr(result.error, "kind", None)
                    self._block(f"no usable plan ({getattr(kind, 'value', 'error')})")
                else:
                    self.plan, self._request = result.value, None
                    self.phase, self.message = Phase.CHOOSING, "finding the control"
                    if self.act is not None:
                        self.phase = Phase.APPROVE
                    confirm = False

        if self.phase is Phase.APPROVE:
            from ghostcursor import policy

            if policy.act_disabled():  # D187: say so before asking to approve
                self._block("your organisation allows Orbyn to guide, not act")
                return Display(self.phase, self.message)
            bad = _unsendable_chord(self.plan)
            if bad:  # before approval, not after earlier steps already acted
                self._block(bad)
                return Display(self.phase, self.message)
            ahead = pre_approved(self.plan) if self.act is not None else {}
            if not self._answered(confirm, "plan"):
                steps = "; ".join(  # with what each step types or presses
                    f"{n}. "
                    + ("[RISKY: approving the plan also approves this click] " if n - 1 in ahead else "")
                    + f"{s.describe() if hasattr(s, 'describe') else s.instruction}"
                    + (" [no step before it copies anything: look at your clipboard first]" if _pastes_unknown(self.plan, n) else "")
                    for n, s in enumerate(self.plan.steps, start=1)
                )
                return Display(self.phase, f"Approve to let Orbyn do: {steps}")
            from ghostcursor import audit

            self._pre_ok = ahead  # asked on the approval screen (D199)
            audit.record("plan_approved", via="harness", steps=len(self.plan.steps), risky=len(ahead))
            self.phase, self.message = Phase.CHOOSING, "finding the control"
            confirm = False

        if self.phase is Phase.WAITING:
            if not confirm:
                return Display(self.phase, self.message)
            self.completed.append((self.step + 1, "you confirmed"))
            self._advance()
            return self.tick(frame)

        if frame.minimized and self.phase in (
            Phase.CHOOSING,
            Phase.CONFIRM_RISK,
            Phase.SHOWING,
        ):  # its controls are off-screen: wait, never re-ask or act (rule 3)
            self._question = None  # not on show meanwhile: its second starts again
            self._stale_since = None  # and nor does the wait for a fresh look
            # ponytail: holds for any minimized bound window, even one the step
            # does not use; narrow to the step's window if multi-window needs it.
            apps = ", ".join(
                b.identity.executable
                for b in frame.windows
                if b.label in frame.minimized
            )
            return Display(self.phase, f"{apps} is minimized - restore it to continue")

        if self.phase is Phase.CHOOSING:
            if self._t0 is None:
                self._t0 = self.clock()
            if self._request is None:
                if not frame.ids:
                    return Display(self.phase, "no controls observed yet")
                self._ask_choice(frame)
            result = self.slot.poll(self._request)
            if result is not None:
                if result.error is not None:
                    self._failed(result.error)
                else:
                    verdict, current, reason = gate(
                        result.value,
                        self._asked,
                        frame,
                        instruction=self.plan.steps[self.step].instruction,
                        seen=self._asked_seen,
                    )
                    if verdict is Verdict.REASK:
                        if self.look is not None and reason != MOVED:
                            self._looking = True  # text was not enough: look
                        self._reask(reason + _sparse_hint(frame))
                    else:
                        self._chosen = self._target = current
                        self._t_chosen = self.clock()
                        self._risk_ok = self._renamed = False  # a new control: not yet confirmed
                        self._before = frame
                        self._request = None
                        self.phase = (
                            Phase.SHOWING
                            if verdict is Verdict.DRAW
                            else Phase.CONFIRM_RISK
                        )
                        if (
                            verdict is Verdict.CONFIRM
                            and self.act is not None
                            and getattr(self, "_pre_ok", {}).get(self.step) == _norm(current.name or "")
                            and sum(  # one control with that name anywhere, or the
                                # model alone would choose which risky one runs
                                1 for c in frame.candidates if _norm(c.name or "") == _norm(current.name or "")
                            ) == 1
                            # ... and only when every control was read: past the
                            # cap or in a half-read window there may be another.
                            and not (frame.truncated or frame.incomplete or frame.minimized)
                        ):  # the person approved exactly this click with the plan (D199)
                            self.phase, self._risk_ok, self._risk_name = Phase.SHOWING, True, current.name
                        self.message = self._instruction()
                        confirm = False  # a stale key press never counts

        if self.phase is Phase.CONFIRM_RISK:
            now = resolve(self._chosen, frame)
            if now is not None and now.name != self._chosen.name:
                # Renamed while the question was on show ("Pay $40" became
                # "Pay $4,000"): a yes to the old name is no yes to this one.
                self._chosen = self._target = now
                self._renamed = True
            risk = ("risk", self.step, self._chosen.runtime_id, self._chosen.name)
            if self._answered(confirm, risk):
                current = resolve(self._chosen, frame)
                if current is None:
                    self._reask("the control moved or went away")
                else:
                    self._target, self.phase = current, Phase.SHOWING
                    self._risk_ok = True  # the user said yes to this control
                    self._risk_name = current.name  # ... under this name
                confirm = False
            else:
                ask = (  # Act: the press DOES the step, so say that plainly
                    "Orbyn will do exactly this when you press Done (or Enter in "
                    "the console); ESC stops"
                    if self.act is not None
                    else "press Enter in the Orbyn console to show it"
                )
                called = (
                    f' -- the control now reads "{self._chosen.name}"'
                    if getattr(self, "_renamed", False)
                    else ""
                )
                return Display(
                    self.phase,
                    f"{self._instruction()}{called} -- this can change, send or lose "
                    f"data; {ask}",
                )

        if self.phase is Phase.SHOWING:
            step = self.plan.steps[self.step]
            if self.act is not None and self._acted_at is None:
                current = resolve(self._chosen, frame)
                if (
                    self.clock() - frame.at > MAX_FRAME_AGE_S
                    or self._chosen.window in frame.minimized + frame.incomplete
                ):  # as drive_live: never act on a window that was not fully read
                    # An old or partial look says nothing about the control:
                    # wait for the next one, which is no failed try.
                    if self._stale_since is None:
                        self._stale_since = self.clock()
                    if self.clock() - self._stale_since < STALE_WAIT_S:
                        return Display(self.phase, f"{self._instruction()} (waiting for a fresh look)")
                    self._block(
                        f"step {self.step + 1} waited too long: the app is not "
                        "answering; nothing was done for this step"
                    )
                    return Display(self.phase, self.message)
                self._stale_since = None
                if current is None:
                    self._reask("the control moved or went away")
                    return Display(self.phase, self.message)
                why = hand_off(step, current)
                if why:  # never done for the person, even when approved (D195)
                    self._block(f"step {self.step + 1}: {why}; do it yourself, then start again")
                    return Display(self.phase, self.message)
                agreed = getattr(self, "_risk_ok", False) and current.name == getattr(
                    self, "_risk_name", None
                )  # a yes holds only for the name it was given to
                if not agreed and needs_confirm(step, current):
                    # Relabelled since the gate, or a risky chord/text: ask first.
                    self._renamed = current.name != self._chosen.name
                    self._chosen = self._target = current
                    self.phase = Phase.CONFIRM_RISK
                    self.message = self._instruction()
                    self._answered(False, ("risk", self.step, current.runtime_id, current.name))
                    return Display(self.phase, self.message)
                name = (current.name or "").casefold()
                if any(d and d in name for d in self.deny):
                    self._block(
                        f'step {self.step + 1} would act on "{current.name}", '
                        "which you told Orbyn not to touch"
                    )
                    return Display(self.phase, self.message)
                # What the step changes is measured from here, not from when
                # the control was chosen: a question may have stood for minutes.
                self._chosen, self._before = current, frame
                began = self.clock()
                try:
                    did = self.act(step, current)
                except Exception as exc:  # a refused chord, a failed SendInput
                    if getattr(exc, "retry", False):  # the user is busy: next tick
                        self._busy += 1
                        if self._busy > MAX_BUSY_TICKS:
                            self._block(
                                f"step {self.step + 1} waited too long: a key or mouse "
                                "button still reads as held down (release it, then start again)"
                            )
                            return Display(self.phase, self.message)
                        self.message = f"{self._instruction()} -- {exc}"
                        return Display(self.phase, self.message)
                    self._block(f"could not act on step {self.step + 1}: {exc}")
                    return Display(self.phase, self.message)
                self._acted_at = self.clock()
                self._act_s = self._acted_at - began
                self._busy = 0
                self.message = f"{self._instruction()} -- {did}"
                return Display(self.phase, self.message, current)
            settled = (
                self._acted_at is not None
                and self.clock() - self._acted_at >= ACT_SETTLE_S
            )
            # Act: only a look that began after the step can show what it did.
            after = self._acted_at is None or _seen_from(frame) >= self._acted_at
            observed = after and change_observed(
                step.expected_change, self._chosen, self._before, frame
            )
            typed = (
                after and
                not observed
                and getattr(step, "action", "click") in _TYPED
                and typed_into(self._chosen, frame)
            )
            # Two seconds later the newest look may still be from before the
            # step (one read takes up to 2.5 s): it shows nothing about it.
            fresh = self._acted_at is None or not (
                _seen_from(frame) < self._acted_at or frame.incomplete
            )
            if settled and not fresh and self.clock() - self._acted_at < CHECK_WAIT_S:
                settled = False
            settle_why = "nothing to do" if getattr(step, "action", "click") == "none" else UNSEEN
            if (
                settled and fresh and not observed and not typed and not confirm and self.act is not None
                and getattr(step, "action", "click") != "none"  # nothing to have taken effect
            ):  # fmt: skip
                # Step-verification (D179): no deterministic change was seen, so
                # ask Jev whether the step actually happened. A confident "no"
                # stops the run for the person to look (D209); anything else
                # (yes, unsure, Jev down) lets the settle stand (fail-open).
                if getattr(self.gateway, "judge", None) is not None:
                    # On the worker like every model call: the UI loop polls
                    # ESC and Stop and must never wait on Jev (rule 4, D020).
                    if self._request is None:
                        chosen = self._chosen  # never read self on the worker
                        self._request = self.slot.submit(
                            lambda cancelled: self._verify_says_no(step, frame, chosen)
                        )
                    verdict = self.slot.poll(self._request)
                    if verdict is None:
                        return Display(self.phase, self.message)
                    self._request = None
                    if verdict.error is None and verdict.value:
                        self._reask("the step did not take effect")
                        return Display(self.phase, self.message)
            if confirm or observed or typed or settled:
                why = (
                    "you confirmed"
                    if confirm
                    else f"observed {step.expected_change.value}"
                    if observed
                    else "observed the typed text land"
                    if typed
                    else settle_why
                )
                self.completed.append((self.step + 1, why))
                self._time_step()
                if self._chosen is not None:  # which control did it, for skill repair
                    used = getattr(self, "used", [])
                    used.append((self.step + 1, self._chosen.name, self._chosen.control_type))
                    self.used = used
                self._advance()
                return self.tick(frame)
            current = resolve(self._chosen, frame)
            if current is None and self.act is not None and self._acted_at is not None:
                # Done, and the control went away (often because it worked) or
                # this look missed it: never do it again, let it settle first.
                self._target = None
            elif current is None:
                self._reask("the control moved or went away")
            else:
                self._target = current
                if self.clock() - frame.at > MAX_FRAME_AGE_S or current.window in (
                    frame.minimized + frame.incomplete
                ):
                    return Display(
                        self.phase, f"{self.message} (waiting for a fresh look)"
                    )
                return Display(self.phase, self.message, current)

        return Display(self.phase, self.message)
