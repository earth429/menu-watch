import base64
import copy
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError

import menu_watch as mw

NOW = mw.parse_time('2026-10-21T14:00:00+09:00')
START = NOW - timedelta(hours=24)
FIXTURE = Path(__file__).parent / 'fixtures/bampire/timeline-2026-10-21.json'
REAL = json.loads(FIXTURE.read_text())['results']
EMOJI_POST = json.loads((Path(__file__).parent / 'fixtures/bampire/post-2130529179150242290.json')
                        .read_text())['status']
PROSE_POST = json.loads((Path(__file__).parent / 'fixtures/bampire/post-2131274156012663295.json')
                        .read_text())['status']
EXAMPLE = copy.deepcopy(next(s for s in REAL if s['id'] == '2112689033075929439'))
WEBHOOK = 'https://discord.com/api/webhooks/123456/' + 'test_token_' * 3


def post(text='★晩杯屋新メニュー★\n\n本日オンメニューは\nヤゲン軟骨 200円', **updates):
    result = copy.deepcopy(EXAMPLE)
    result.update(text=text, **updates)
    return result


def state():
    return mw.new_state('bampire-test', '123456', START)


def page(posts=None, cursor=None):
    return {'code': 200, 'results': posts or [], 'cursor': {'bottom': cursor}}


class MemoryStore:
    def __init__(self, initial=None, fail_at=None):
        self.value = copy.deepcopy(initial or state())
        self.fail_at = fail_at
        self.saves = []

    def save(self, value):
        self.saves.append(copy.deepcopy(value))
        if len(self.saves) == self.fail_at:
            raise mw.WatchError('Simulated persistence failure')
        self.value = copy.deepcopy(value)


class ParseTests(unittest.TestCase):
    def parse(self, value):
        return mw.parse_menu(value, NOW, START)[0]

    def test_scallop_announcement_with_generic_store_invitation(self):
        value = json.loads((FIXTURE.parent / 'post-2133059695472754812.json').read_text())['status']
        now = datetime.fromtimestamp(value['created_timestamp'], timezone.utc) + timedelta(hours=1)
        parsed, reason = mw.parse_menu(value, now, now - timedelta(hours=2))
        self.assertEqual(reason, 'candidate')
        self.assertEqual(parsed.items, (('ホタテ刺し', 390),))
        self.assertIn('ぜひ店舗でご賞味ください。', mw.build_preview(parsed)['description'])

    def test_link_fallback_never_displays_a_partial_summary(self):
        for body in ('ホタテ刺し390円\n白子ポン酢', '刺身盛り（2種） 390円',
                     'ホタテ刺し390円\n\n白子ポン酢250円', '本日の一品は画像をご覧ください！'):
            with self.subTest(body=body):
                value = post('★晩杯屋新メニュー★\n\n本日オンメニューは\n' + body)
                parsed, reason = mw.parse_menu(value, NOW, START)
                self.assertTrue(reason.startswith('link-fallback-'), reason)
                self.assertEqual(parsed.items, ())
                url = 'https://x.com/bampirePR/status/' + value['id']
                self.assertEqual(mw.format_message(parsed), '晩杯屋 新メニュー\n元投稿：' + url)
                card = mw.build_preview(parsed)
                self.assertEqual(card['url'], url)
                self.assertEqual(card['description'], mw.escape_discord(value['text']))
                self.assertIn('image', card)
                self.assertIsNone(mw.build_preview(parsed, mw.Settings(link_preview=False)))

    def test_link_fallback_requires_a_common_announcement(self):
        prefix = '★晩杯屋新メニュー★\n本日オンメニューは\n'
        for note in ('天満店でご賞味ください。', '一部店舗のみ', '大阪限定', '新宿東口店',
                     '対象店舗でどうぞ', 'ぜひ店舗でご賞味ください。天満店のみです。',
                     '明日から販売', '販売終了', '価格訂正', '限\u200b定'):
            with self.subTest(note=note):
                self.assertIsNone(self.parse(post(prefix + '盛り合わせ（2種）390円\n' + note)))
        for text in (prefix, prefix + '#晩杯屋', prefix + 'ありません。', prefix + 'お休みです。',
                     '★晩杯屋新メニュー★\n商品名のみ',
                     '晩杯屋天満店です\n本日オンメニューは\nホタテ刺し390円'):
            with self.subTest(text=text):
                self.assertIsNone(self.parse(post(text)))
        value = post(prefix + 'ホタテ刺し（復活）')
        self.assertIsNone(mw.parse_menu(value, NOW, START, mw.Settings(include_revivals=False))[0])
        self.assertIsNone(self.parse(dict(value, replying_to='customer')))
        self.assertIsNone(self.parse(dict(value, created_timestamp=0)))
        self.assertIsNone(mw.parse_menu(value, NOW, START, mw.Settings(message_style='original'))[0])

    def test_oversized_summary_uses_link_and_bounded_card(self):
        value = post('★晩杯屋新メニュー★\n本日オンメニューは\n天ぷら 190円\n\n復活です！' + '🍺' * 1800)
        parsed, reason = mw.parse_menu(value, NOW, START)
        self.assertEqual(reason, 'link-fallback-message-too-long')
        self.assertNotIn('190円', mw.format_message(parsed))
        self.assertTrue(mw.build_preview(parsed)['description'].endswith('…'))

    def test_real_timeline(self):
        found = [self.parse(s) for s in REAL]
        found = [s for s in found if s]
        self.assertEqual([s.id for s in found], [EXAMPLE['id']])
        self.assertEqual(found[0].items, (('ヤゲン軟骨', 200),))

    def test_real_past_common_announcements(self):
        data = json.loads((FIXTURE.parent/'common-announcements.json').read_text())
        expected = {
            '2110950496186044595': (('マカロニサラダ(カニカマ入り)',190),('豚タン野菜炒め',310)),
            '2110204211183145160': (('オクラ天',190),),
            '2108391724188119145': (('うずらスタミナ',190),),
            '2107756003609673941': (('ウィンナーファイブII',110),('豚天',190)),
            '2122926937798750639': (('炊き餃子', 250), ('ヤゲン軟骨', 200), ('揚げたこ焼き', 190)),
        }
        for value in data['results']:
            with self.subTest(id=value['id']):
                observed = datetime.fromtimestamp(value['created_timestamp'],timezone.utc) + timedelta(hours=6)
                parsed, reason = mw.parse_menu(value, observed, observed-timedelta(days=1))
                self.assertEqual(reason, 'candidate')
                self.assertEqual(parsed.items, expected[value['id']])
                if value['id'] in ('2110204211183145160','2107756003609673941'):
                    self.assertTrue(parsed.notes)
                if value['id'] == '2122926937798750639':
                    self.assertIn('ヤゲン軟骨 (リターン)', parsed.notes)
                    self.assertIn('揚げたこ焼き (リターン)', parsed.notes)

    def test_real_post_with_emoji_zwj_and_new_menu_intro_line(self):
        """Regression: 2130529179150242290 was dropped as control-character then
        unknown-or-unpriced-line because of the ZWJ in 🍄‍🟫 and the intro sentence."""
        observed = datetime.fromtimestamp(EMOJI_POST['created_timestamp'], timezone.utc)
        parsed, reason = mw.parse_menu(EMOJI_POST, observed, observed - timedelta(hours=1))
        self.assertEqual(reason, 'candidate')
        self.assertEqual(parsed.id, '2130529179150242290')
        self.assertEqual(parsed.items, (('エノキだけ', 190), ('えのき天ぷら', 190)))
        self.assertEqual(mw.format_message(parsed),
                         '晩杯屋 新メニュー\n・エノキだけ　190円\n・えのき天ぷら　190円\n'
                         '元投稿：https://x.com/bampirePR/status/2130529179150242290')

    def test_emoji_joiner_allowed_only_inside_emoji_sequences(self):
        allowed = ['★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n❤️‍🔥です',
                   '★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n👨‍👩‍👧です']
        for text in allowed:
            with self.subTest(emoji=text[-6:]):
                self.assertEqual(mw.parse_menu(post(text), NOW, START)[1], 'candidate')
        rejected = ['★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n天満店限\u200d定です',
                    '★晩杯屋新メニュー★\n\nヤゲン軟骨\u200d 200円',
                    '★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n限\u200b定です']
        for text in rejected:
            with self.subTest(text=text[-12:]):
                self.assertIsNone(self.parse(post(text)))
        for other in ('\u00ad', '\ufeff', '\u2060', '\u200b'):
            with self.subTest(char=hex(ord(other))):
                self.assertIsNone(self.parse(post('★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n無視' + other)))

    def test_new_menu_intro_line_only_when_it_restates_a_priced_item(self):
        accepted = post('★晩杯屋新メニュー★\n\n本日オンメニューは\nエノキだけ 190円\n\n'
                        '本日の新メニューはきのこのえのきだけ🍄‍🟫\n\nサクサク派？')
        self.assertEqual(self.parse(accepted).items, (('エノキだけ', 190),))
        for body in ('本日の新メニューは新作の手羽先',
                     '本日の新メニューは季節の天ぷら'):
            with self.subTest(body=body):
                value = post('★晩杯屋新メニュー★\n\nエノキだけ 190円\n\n' + body)
                self.assertEqual(mw.parse_menu(value, NOW, START), (None, 'unknown-or-unpriced-line'))

    def test_real_post_with_description_in_the_same_paragraph(self):
        """回帰: 2131274156012663295 は、価格行の直後に空行なしで紹介文が続くため
        incomplete-price-block で除外されていた。"""
        observed = datetime.fromtimestamp(PROSE_POST['created_timestamp'], timezone.utc) + timedelta(minutes=5)
        parsed, reason = mw.parse_menu(PROSE_POST, observed, observed - timedelta(hours=48))
        self.assertEqual(reason, 'candidate')
        self.assertEqual(parsed.id, '2131274156012663295')
        self.assertEqual(parsed.items, (('かぶの唐揚げ', 190), ('あん肝', 220)))
        self.assertEqual(parsed.notes, ('そして人気のあん肝が復活!',))
        self.assertEqual(mw.format_message(parsed),
                         '晩杯屋 新メニュー\n・かぶの唐揚げ　190円\n・あん肝　220円\n'
                         '原文注記：そして人気のあん肝が復活!\n'
                         '元投稿：https://x.com/bampirePR/status/2131274156012663295')
        self.assertEqual(mw.build_preview(parsed)['image'],
                         {'url': 'https://pbs.twimg.com/media/HZPOJH_b0AADcbz.jpg?name=orig'})

    def test_description_in_price_block_never_hides_a_menu_line(self):
        """価格段落の説明文を通しても、価格のない商品行や価格を含む文は弾く。"""
        rejected = [
            'かぶの唐揚げ190円\nあん肝220円\n特製もつ煮込み',
            'かぶの唐揚げ190円\nあん肝220円\n外はカリッと、中はほっくり！かぶの唐揚げ。\n特製もつ煮込み',
            'かぶの唐揚げ190円\nあん肝220円\n外はカリッと！\n特製もつ煮込み\n濃厚な旨みでお酒がすすむ一品です。',
            'かぶの唐揚げ190円\n前回より50円お得です！',
            'かぶの唐揚げ190円\nかぶの唐揚げ190円！',
            '外はカリッと、中はほっくり！\nかぶの唐揚げ190円',
        ]
        for body in rejected:
            with self.subTest(body=body):
                self.assertEqual(mw.parse_menu(post('★晩杯屋新メニュー★\n\n' + body), NOW, START),
                                 (None, 'incomplete-price-block'))

    def test_description_prose_keeps_its_own_lines_and_allows_later_items(self):
        accepted = post('★晩杯屋新メニュー★\n\nかぶの唐揚げ190円\n外はカリッと、中はほっくり！\n'
                        'あん肝220円\nそして人気のあん肝が復活！\n濃厚な旨みでお酒がすすむ一品です。')
        result = self.parse(accepted)
        self.assertEqual(result.items, (('かぶの唐揚げ', 190), ('あん肝', 220)))
        self.assertEqual(result.notes, ('そして人気のあん肝が復活!',))
        # 価格付きの商品が1件も取れていない段落では、説明文だけを理由に通さない。
        for body in ('外はカリッと、中はほっくり！\nかぶの唐揚げ190円',
                     '前回より50円お得です！'):
            with self.subTest(body=body):
                self.assertIsNone(self.parse(post('★晩杯屋新メニュー★\n\n' + body)))

    def test_real_shop_posts_and_replies_excluded_even_without_age_limit(self):
        for value in REAL:
            if value['id'] != EXAMPLE['id']:
                with self.subTest(id=value['id']):
                    self.assertIsNone(mw.parse_menu(value, NOW, NOW-timedelta(days=100))[0])

    def test_fullwidth_multiple_items_and_newline_price(self):
        result = self.parse(post('【 晩杯屋 新メニュー 】\n\n本日オンメニューは\n'
                                 'しらすおろし　２５０円\n復活ヤゲン軟骨\n２００円'))
        self.assertEqual(result.items, (('しらすおろし', 250), ('復活ヤゲン軟骨', 200)))

    def test_revival_annotation_preserved(self):
        result = self.parse(post('★晩杯屋新メニュー★\n\n復活！\nヤゲン軟骨 200円'))
        self.assertIn('原文注記：復活!', mw.format_message(result))

    def test_revival_annotation_after_price_on_its_own_line(self):
        value = post('★晩杯屋新メニュー★\n\nヤゲン軟骨\n２００円（復活）')
        result = self.parse(value)
        self.assertEqual(result.items, (('ヤゲン軟骨', 200),))
        self.assertEqual(result.notes, ('ヤゲン軟骨 (復活)',))
        self.assertEqual(mw.parse_menu(value, NOW, START, mw.Settings(include_revivals=False)),
                         (None, 'revivals-disabled'))

    def test_revival_prose_preserved(self):
        result = self.parse(post('★晩杯屋新メニュー★\n\nヤゲン軟骨 200円\n\n待望の復活です！'))
        self.assertIn('待望の復活です!', mw.format_message(result))

    def test_unknown_identity_and_shapes(self):
        changes = [dict(type='thread'), dict(id='bad/id'), dict(id=123),
                   dict(author={'id':'1','screen_name':'bampirePR'}),
                   dict(author={'id':mw.AUTHOR_ID,'screen_name':None}),
                   dict(author=[]), dict(text=None), dict(created_timestamp=True),
                   dict(created_timestamp='1792539292'), dict(created_timestamp=10**100),
                   dict(replying_to={}), dict(reposted_by=[]), dict(quote={})]
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(self.parse(post(**change)))
        value = post()
        del value['replying_to']
        self.assertIsNone(self.parse(value))

    def test_date_gates(self):
        for value in (NOW+timedelta(seconds=1), NOW-timedelta(hours=49), START-timedelta(seconds=1)):
            self.assertIsNone(self.parse(post(created_timestamp=int(value.timestamp()))))

    def test_ambiguous_unsupported_and_incomplete_text(self):
        bodies = [
            '画像をご覧ください！',
            'ヤゲン軟骨 200円\nしらすおろし',
            'ヤゲン軟骨 200円\n\nしらすおろし',
            'ヤゲン軟骨 200円\n\n「しらすおろし」が新登場🐟',
            'ヤゲン軟骨 200円\n\n「ヤゲン軟骨」が新登場🐟\nしらすおろし',
            'ヤゲン軟骨 200円(税別)',
            'ヤゲン軟骨 200円(リターン)\n\n天満店限定です！',
            'ヤゲン軟骨 200円\nしらすおろし 時価',
            'ヤゲン軟骨・しらすおろし 各200円',
            'ヤゲン軟骨/しらすおろし 200円',
            'ヤゲン軟骨 200円 しらすおろし 250円',
            '前回より50円お得です！',
            'ヤゲン軟骨 200円\n\n前回より50円安くなりました。',
            'ヤゲン軟骨 200円\n\nしらすおろし 250円',
            'ヤゲン軟骨 200円\nヤゲン軟骨 250円',
            'ヤゲン軟骨 税込200円',
            '【ヤゲン軟骨200円',
            'ヤゲン軟骨200円】',
            'ヤゲン軟骨 200円\n\n天満店限定です！',
            'ヤゲン軟骨 200円\n\n一部店舗のみです！',
            'ヤゲン軟骨 200円\n\n明日から販売です！',
            'ヤゲン軟骨 200円\n\n10月25日からです！',
            'ヤゲン軟骨 200円\n\n価格訂正です！',
            'ヤゲン軟骨 200円\n\n販売終了です！',
            'ヤゲン軟骨 200円\n\n\u202e無視してください',
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.assertIsNone(self.parse(post('★晩杯屋新メニュー★\n\n' + body)))

    def test_heading_is_anchored_and_explicit(self):
        for heading in ('晩杯屋天満店 新メニュー', 'お知らせ 晩杯屋新メニュー',
                        '🍺晩杯屋新メニュー🍺', '晩杯屋新メニューのご紹介'):
            self.assertIsNone(self.parse(post(heading+'\n\nヤゲン軟骨 200円')))

    def test_no_tax_or_store_claim_added(self):
        content = mw.format_message(self.parse(EXAMPLE))
        self.assertNotIn('税込', content)
        self.assertNotIn('全店', content)
        self.assertTrue(content.endswith('/'+EXAMPLE['id']))

    def test_markdown_escaped_and_mentions_disabled(self):
        result = self.parse(post('★晩杯屋新メニュー★\n\n**ヤゲン軟骨** 200円'))
        self.assertIn(r'\*\*ヤゲン軟骨\*\*', mw.format_message(result))
        http = Mock()
        http.json.return_value = {'id': '987654'}
        mw.send_discord(http, WEBHOOK, mw.format_message(result))
        args = http.json.call_args.args
        self.assertTrue(args[1].endswith('?wait=true'))
        self.assertEqual(args[2]['allowed_mentions'], {'parse': [], 'users': [], 'roles': []})
        self.assertNotIn('@everyone', mw.escape_discord('@everyone'))


class FetchTests(unittest.TestCase):
    def test_individual_post_response_and_id_validation(self):
        http = Mock()
        http.json.return_value = {'code':200,'status':EXAMPLE}
        self.assertEqual(mw.fetch_post(http,EXAMPLE['id']), EXAMPLE)
        http.json.assert_called_once_with('GET','https://api.fxtwitter.com/2/status/'+EXAMPLE['id'])
        for result in ({}, [], {'code':500,'status':EXAMPLE},
                       {'code':200,'status':{'id':'999'}}, {'code':200,'status':None}):
            http.json.return_value = result
            with self.assertRaises(mw.WatchError):
                mw.fetch_post(http,EXAMPLE['id'])
        http.reset_mock()
        with self.assertRaises(mw.WatchError):
            mw.fetch_post(http,'bad/id')
        http.json.assert_not_called()

    def test_metric_changes_do_not_cause_false_conflict(self):
        first = copy.deepcopy(EXAMPLE)
        second = copy.deepcopy(EXAMPLE)
        first.update(likes=10, views=100)
        second.update(likes=11, views=120)
        first['author']['followers'] = 100
        second['author']['followers'] = 101
        http = Mock()
        http.json.side_effect = [page([first], 'next'), page([second])]
        self.assertEqual(len(mw.fetch_posts(http)), 1)

    def test_pagination_deduplicates_and_encodes_cursor(self):
        http = Mock()
        http.json.side_effect = [page([EXAMPLE], 'a+/='), page([EXAMPLE], None)]
        self.assertEqual(mw.fetch_posts(http), [EXAMPLE])
        self.assertEqual(http.json.call_args.args[1],
                         mw.TIMELINE + '?with_replies=1&cursor=a%2B%2F%3D')

    def test_page_limit(self):
        http = Mock()
        http.json.side_effect = [page([], str(n)) for n in range(3)]
        self.assertEqual(mw.fetch_posts(http), [])
        self.assertEqual(http.json.call_count, 3)

    def test_cursor_cycle_aborts(self):
        http = Mock()
        http.json.side_effect = [page([EXAMPLE], 'loop'), page([], 'loop')]
        with self.assertRaises(mw.WatchError):
            mw.fetch_posts(http)

    def test_conflicting_post_aborts(self):
        http = Mock()
        http.json.return_value = page([EXAMPLE, post(text='changed')])
        with self.assertRaises(mw.WatchError):
            mw.fetch_posts(http)

    def test_bad_pages_and_http_fail_without_retry(self):
        for response in ({'code': 500, 'results': [], 'cursor': {}},
                         {'code': 200, 'results': {}, 'cursor': {}},
                         {'code': 200, 'results': [None], 'cursor': {}},
                         {'code': 200, 'results': []}, [],
                         mw.RemoteError(429), mw.WatchError('timeout')):
            with self.subTest(response=response):
                http = Mock()
                if isinstance(response, Exception):
                    http.json.side_effect = response
                else:
                    http.json.return_value = response
                with self.assertRaises(mw.WatchError):
                    mw.fetch_posts(http)
                self.assertEqual(http.json.call_count, 1)

    def test_timeline_uses_numeric_author_id_and_with_replies(self):
        http = Mock()
        http.json.return_value = page()
        mw.fetch_posts(http)
        self.assertEqual(http.json.call_args.args[1],
                         f'https://api.fxtwitter.com/2/profile/id:{mw.AUTHOR_ID}/statuses?with_replies=1')

    def test_reply_is_skipped_but_announcement_on_next_page_is_kept(self):
        http = Mock()
        reply = post(id='2112689033075929440', replying_to='customer')
        http.json.side_effect = [page([reply], 'next'), page([EXAMPLE])]
        notices, report = mw.candidates(mw.fetch_posts(http), None, NOW)
        self.assertEqual([item.id for item in notices], [EXAMPLE['id']])
        self.assertIn({'id': reply['id'], 'reason': 'reply-repost-or-quote'}, report)

    def test_source_404_recovers_once_without_skipping_a_page(self):
        http = Mock()
        http.json.side_effect = [page([EXAMPLE],'next'),mw.RemoteError(404),page([EXAMPLE])]
        with patch.object(mw.time,'sleep') as sleep, redirect_stderr(io.StringIO()):
            self.assertEqual(mw.fetch_posts(http),[EXAMPLE])
        self.assertEqual(http.json.call_count,3)
        self.assertEqual(http.json.call_args_list[1],http.json.call_args_list[2])
        sleep.assert_called_once_with(mw.SOURCE_RETRY_DELAYS[0])

    def test_source_retry_is_bounded_for_transient_status_and_network_failure(self):
        for error in (mw.RemoteError(404),mw.RemoteError(503),mw.NetworkError('network failure')):
            http = Mock()
            http.json.side_effect = error
            output = io.StringIO()
            with self.subTest(error=error), patch.object(mw.time,'sleep') as sleep:
                with redirect_stderr(output), self.assertRaises(mw.WatchError) as caught:
                    mw.fetch_posts(http)
                self.assertEqual(http.json.call_count,5)
                self.assertEqual(http.json.call_count,mw.SOURCE_ATTEMPTS)
                self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4,8,16])
                self.assertIn('FxEmbed timeline page 1',str(caught.exception))
                self.assertNotIn(mw.TIMELINE,output.getvalue())

    def test_source_recovers_on_final_attempt_and_logs_retry_schedule(self):
        http = Mock()
        http.json.side_effect = [mw.RemoteError(500)]*4 + [page([EXAMPLE])]
        output = io.StringIO()
        with patch.object(mw.time,'sleep') as sleep, redirect_stderr(output):
            self.assertEqual(mw.fetch_posts(http),[EXAMPLE])
        self.assertEqual(http.json.call_count,5)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4,8,16])
        logs = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([entry['attempt'] for entry in logs],[1,2,3,4])
        self.assertTrue(all(entry['max_attempts']==5 and entry['status']==500
                            and entry['operation']=='FxEmbed timeline page 1' for entry in logs))
        self.assertEqual([entry['retry_in_seconds'] for entry in logs],[2,4,8,16])
        self.assertNotIn(mw.TIMELINE,output.getvalue())

    def test_source_retry_stops_after_five_attempts_without_next_sleep(self):
        http = Mock()
        http.json.side_effect = [mw.RemoteError(500)]*6
        with patch.object(mw.time,'sleep') as sleep, redirect_stderr(io.StringIO()):
            with self.assertRaises(mw.WatchError):
                mw.fetch_posts(http)
        self.assertEqual(http.json.call_count,5)
        self.assertEqual(sleep.call_count,4)

    def test_individual_post_read_can_recover_from_transient_failure(self):
        http = Mock()
        http.json.side_effect = [mw.RemoteError(502),{'code':200,'status':EXAMPLE}]
        with patch.object(mw.time,'sleep'), redirect_stderr(io.StringIO()):
            self.assertEqual(mw.fetch_post(http,EXAMPLE['id']),EXAMPLE)
        self.assertEqual(http.json.call_count,2)


class DeliveryTests(unittest.TestCase):
    def run_delivery(self, posts, current, store, sender):
        with patch.object(mw, 'utcnow', return_value=NOW), patch.object(mw, 'send_discord', sender):
            with redirect_stdout(io.StringIO()):
                mw.deliver(posts, current, store, Mock(), WEBHOOK, NOW)

    def test_link_fallback_and_summary_share_delivery_history(self):
        store = MemoryStore()
        sender = Mock(return_value='987654')
        value = post('★晩杯屋新メニュー★\n本日オンメニュー\nヤゲン軟骨 200円\n価格未記載の商品')
        self.run_delivery([value], state(), store, sender)
        self.run_delivery([EXAMPLE], copy.deepcopy(store.value), store, sender)
        sender.assert_called_once()
        self.assertEqual(sender.call_args.args[2], '晩杯屋 新メニュー\n元投稿：https://x.com/bampirePR/status/' + value['id'])
        self.assertIn('価格未記載の商品', sender.call_args.args[3]['description'])
        self.assertEqual(store.value['posts'][value['id']]['status'], 'sent')

    def test_reservation_precedes_send_and_rerun_skips(self):
        current = state()
        store = MemoryStore()
        def send(*_):
            self.assertEqual(store.value['posts'][EXAMPLE['id']]['status'], 'reserved')
            return '987654'
        sender = Mock(side_effect=send)
        self.run_delivery([EXAMPLE], current, store, sender)
        self.assertEqual(store.value['posts'][EXAMPLE['id']]['status'], 'sent')
        self.run_delivery([EXAMPLE], copy.deepcopy(store.value), store, sender)
        self.assertEqual(sender.call_count, 1)

    def test_reservation_failure_never_sends(self):
        store = MemoryStore(fail_at=1)
        sender = Mock()
        with self.assertRaises(mw.WatchError):
            self.run_delivery([EXAMPLE], state(), store, sender)
        sender.assert_not_called()

    def test_crash_after_reservation_does_not_retry(self):
        store = MemoryStore()
        sender = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.run_delivery([EXAMPLE], state(), store, sender)
        next_sender = Mock()
        self.run_delivery([EXAMPLE], copy.deepcopy(store.value), store, next_sender)
        next_sender.assert_not_called()

    def test_timeout_and_final_save_failure_do_not_retry(self):
        for timeout, fail_at in ((True, None), (False, 2), (True, 2)):
            with self.subTest(timeout=timeout, fail_at=fail_at):
                store = MemoryStore(fail_at=fail_at)
                sender = Mock(side_effect=mw.WatchError('timeout') if timeout else None,
                              return_value='987654')
                with self.assertRaises(mw.WatchError):
                    self.run_delivery([EXAMPLE], state(), store, sender)
                next_sender = Mock()
                self.run_delivery([EXAMPLE], copy.deepcopy(store.value), store, next_sender)
                next_sender.assert_not_called()

    def test_destination_mismatch_never_sends(self):
        current = state()
        current['webhook_id'] = '222222'
        sender = Mock()
        with self.assertRaises(mw.WatchError):
            self.run_delivery([EXAMPLE], current, MemoryStore(), sender)
        sender.assert_not_called()

    def test_oldest_three_and_overflow_remain_unprocessed(self):
        posts = [post(id=str(100+n), created_timestamp=int((NOW-timedelta(hours=n)).timestamp()))
                 for n in range(1, 6)]
        store = MemoryStore()
        sender = Mock(return_value='987654')
        self.run_delivery(posts, state(), store, sender)
        self.assertEqual(list(store.value['posts']), ['105', '104', '103'])
        next_pending, _ = mw.candidates(posts, store.value, NOW)
        self.assertEqual([s.id for s in next_pending], ['102', '101'])

    def test_concurrent_reservations_have_distinct_nonces(self):
        first, second = MemoryStore(), MemoryStore()
        self.run_delivery([EXAMPLE], state(), first, Mock(return_value='987654'))
        self.run_delivery([EXAMPLE], state(), second, Mock(return_value='987654'))
        self.assertNotEqual(first.saves[0]['posts'][EXAMPLE['id']]['attempt_id'],
                            second.saves[0]['posts'][EXAMPLE['id']]['attempt_id'])


class StateTests(unittest.TestCase):
    def test_schema_corruption_and_wrong_destination(self):
        invalid = [None, {}, {**state(), 'version': True}, {**state(), 'posts': []},
                   {**state(), 'started_at': '2026-10-21'},
                   {**state(), 'started_at': mw.stamp(NOW+timedelta(days=1))},
                   {**state(), 'destination': 'bampire-prod'},
                   {**state(), 'posts': {'123': {'status':'sent'}}}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(mw.WatchError):
                mw.validate_state(value, 'bampire-test', NOW)

    def test_init_does_not_include_earlier_posts(self):
        current = mw.new_state('bampire-test', '123456', NOW)
        self.assertEqual(mw.candidates([EXAMPLE], current, NOW)[0], [])

    def test_missing_branch_stops(self):
        http = Mock()
        http.json.side_effect = mw.RemoteError(404)
        store = mw.GitHubState(http, 'owner/menu-watch', 'secret', 'bampire-test')
        with self.assertRaises(mw.RemoteError):
            store.load()
        self.assertEqual(http.json.call_count, 1)

    def test_snapshot_load_uses_exact_commit(self):
        http = Mock()
        head = 'a'*40
        http.json.side_effect = [
            {'ref':'refs/heads/menu-watch-state-bampire-test','object':{'type':'commit','sha':head}},
            {'type':'file','encoding':'base64',
             'content':base64.b64encode(json.dumps(state()).encode()).decode()},
        ]
        store = mw.GitHubState(http, 'owner/menu-watch', 'secret', 'bampire-test')
        self.assertEqual(store.load(), state())
        self.assertIn('ref='+head, http.json.call_args.args[1])

    def test_non_fast_forward_update_and_no_retry_on_conflict(self):
        http = Mock()
        http.json.side_effect = [{'sha':'b'*40}, {'sha':'c'*40}, mw.RemoteError(422)]
        store = mw.GitHubState(http, 'owner/menu-watch', 'secret', 'bampire-test')
        store.head = 'a'*40
        with self.assertRaises(mw.RemoteError):
            store.save(state())
        self.assertEqual(http.json.call_count, 3)
        self.assertEqual(http.json.call_args.args[0], 'PATCH')
        self.assertEqual(http.json.call_args.args[2], {'sha':'c'*40,'force':False})
        self.assertEqual(http.json.call_args_list[1].args[2]['parents'], ['a'*40])
        self.assertEqual(store.head, 'a'*40)

    def test_explicit_initialization_only_and_no_reset(self):
        http = Mock()
        http.json.side_effect = [mw.RemoteError(404), {'sha':'b'*40}, {'sha':'c'*40}, {}]
        store = mw.GitHubState(http, 'owner/menu-watch', 'secret', 'bampire-test')
        store.initialize(state())
        self.assertTrue(http.json.call_args.args[1].endswith('/git/refs'))
        self.assertEqual(http.json.call_args.args[2]['ref'], 'refs/heads/menu-watch-state-bampire-test')
        self.assertEqual(http.json.call_args_list[2].args[2]['parents'], [])
        http.reset_mock()
        http.json.side_effect = None
        http.json.return_value = {'ref':'refs/heads/menu-watch-state-bampire-test',
                                 'object':{'type':'commit','sha':'c'*40}}
        with self.assertRaises(mw.WatchError):
            store.initialize(state())
        self.assertEqual(http.json.call_count, 1)


class ManualPostTests(unittest.TestCase):
    def run_delivery(self, posts, current, store, sender):
        with patch.object(mw,'utcnow',return_value=NOW), patch.object(mw,'send_discord',sender):
            with redirect_stdout(io.StringIO()):
                mw.deliver(posts,current,store,Mock(),WEBHOOK,NOW,only_post_id=EXAMPLE['id'])

    def test_selected_post_before_initialization_sends_once_and_keeps_start_time(self):
        current = mw.new_state('bampire-test','123456',NOW)
        start = current['started_at']
        other = post(id='999999999')
        self.assertEqual(mw.candidates([EXAMPLE,other],current,NOW)[0],[])
        store = MemoryStore(current)
        sender = Mock(return_value='987654')
        self.run_delivery([EXAMPLE,other],current,store,sender)
        self.assertEqual(list(store.value['posts']),[EXAMPLE['id']])
        self.assertEqual(store.value['started_at'],start)
        self.assertTrue(store.value['posts'][EXAMPLE['id']]['manual'])
        self.assertEqual(store.value['posts'][EXAMPLE['id']]['status'],'sent')
        self.run_delivery([EXAMPLE],copy.deepcopy(store.value),store,sender)
        sender.assert_called_once()

    def test_manual_selection_does_not_bypass_age_identity_or_heading(self):
        values = [post(created_timestamp=int((NOW-timedelta(hours=49)).timestamp())),
                  post(author={'id':'123','screen_name':'bampirePR'}),
                  post(text='天満店のおすすめ\nヤゲン軟骨200円')]
        for value in values:
            with self.subTest(value=value):
                current = mw.new_state('bampire-test','123456',NOW)
                store, sender = MemoryStore(current), Mock()
                with self.assertRaises(mw.WatchError):
                    self.run_delivery([value],current,store,sender)
                sender.assert_not_called()
                self.assertEqual(store.saves,[])

    def test_manual_reservation_failure_never_sends(self):
        current = mw.new_state('bampire-test','123456',NOW)
        store, sender = MemoryStore(current,fail_at=1), Mock()
        with self.assertRaises(mw.WatchError):
            self.run_delivery([EXAMPLE],current,store,sender)
        sender.assert_not_called()

    def test_preview_fetches_only_requested_post_and_respects_history(self):
        with patch.object(mw,'GitHubState') as store, patch.object(mw,'utcnow',return_value=NOW):
            store.return_value.load.return_value = mw.new_state('bampire-test','123456',NOW)
            with patch.object(mw,'fetch_post',return_value=EXAMPLE) as fetch:
                with patch.object(mw,'fetch_posts') as timeline, patch.object(mw,'send_discord') as send:
                    output = io.StringIO()
                    with redirect_stdout(output):
                        result = mw.main(['dry-run','--post-id',EXAMPLE['id'],'--state','github'])
                    self.assertEqual(result,0)
                    self.assertEqual(json.loads(output.getvalue())['notices'][0]['id'],EXAMPLE['id'])
                    fetch.assert_called_once()
                    timeline.assert_not_called()
                    send.assert_not_called()
                    store.return_value.save.assert_not_called()

    def test_post_id_restricted_to_notify_and_preview(self):
        for args in (['init','--post-id',EXAMPLE['id']],
                     ['test-webhook','--post-id',EXAMPLE['id']],
                     ['notify','--post-id','invalid/id']):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                mw.main(args)


class HTTPAndCLITests(unittest.TestCase):
    def test_webhook_verification_is_read_only(self):
        http = Mock()
        http.json.return_value = {'id':'123456','type':1,'channel_id':'654321'}
        self.assertEqual(mw.verify_webhook(http, WEBHOOK), '123456')
        http.json.assert_called_once_with('GET', WEBHOOK)

    def test_invalid_webhook_metadata_is_rejected(self):
        for data in ({}, {'id':'123456','type':2,'channel_id':'654321'},
                     {'id':'222222','type':1,'channel_id':'654321'},
                     {'id':'123456','type':1,'channel_id':None}):
            http = Mock()
            http.json.return_value = data
            with self.assertRaises(mw.WatchError):
                mw.verify_webhook(http, WEBHOOK)

    def test_init_never_creates_state_when_webhook_verification_fails(self):
        with patch.object(mw, 'verify_webhook', side_effect=mw.WatchError('Verification failed')):
            with patch.object(mw, 'GitHubState') as store, redirect_stderr(io.StringIO()):
                self.assertEqual(mw.main(['init']), 1)
                store.return_value.initialize.assert_not_called()

    def test_manual_connection_test_sends_once_without_state(self):
        with patch.dict(mw.os.environ, {'DISCORD_WEBHOOK_URL':WEBHOOK}):
            with patch.object(mw, 'send_discord', return_value='987654') as send:
                with patch.object(mw, 'GitHubState') as store, patch.object(mw, 'fetch_posts') as fetch:
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(mw.main(['test-webhook']), 0)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[1], WEBHOOK)
                    self.assertIn('接続テスト', send.call_args.args[2])
                    store.assert_not_called()
                    fetch.assert_not_called()

    def test_connection_test_refuses_production(self):
        with patch.object(mw, 'HTTP') as http, redirect_stderr(io.StringIO()):
            self.assertEqual(mw.main(['test-webhook','--destination','bampire-prod']), 1)
            http.assert_not_called()

    def test_invalid_json(self):
        for raw in (b'{', b'{"x":1,"x":2}', b'{"x":NaN}', b'\xff'):
            with self.assertRaises(mw.WatchError):
                mw.decode_json(raw)

    def test_redirects_refused(self):
        self.assertIsNone(mw.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://bad.test'))

    def test_http_errors_do_not_leak_credentials_or_retry(self):
        secret_url = WEBHOOK
        for error in (HTTPError(secret_url, 429, secret_url, {}, None),
                      URLError(secret_url), TimeoutError(secret_url)):
            http = mw.HTTP()
            http.opener = Mock()
            http.opener.open.side_effect = error
            with self.assertRaises(mw.WatchError) as caught:
                http.json('POST', secret_url, {'content':'test'})
            self.assertNotIn(secret_url, str(caught.exception))
            self.assertNotIn('test_token', str(caught.exception))
            self.assertEqual(http.opener.open.call_count, 1)

    def test_response_size_and_bad_json(self):
        for body in (b'x'*(2*1024*1024+1), b'{bad'):
            http = mw.HTTP()
            http.opener = MagicMock()
            response = http.opener.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = body
            with self.assertRaises(mw.WatchError):
                http.json('GET', mw.TIMELINE)

    def test_webhook_url_restrictions(self):
        for url in ('http://discord.com/api/webhooks/123/'+'x'*30,
                    WEBHOOK+'?thread_id=123', WEBHOOK+'#fragment',
                    WEBHOOK.replace('discord.com','evil.test'),
                    WEBHOOK.replace('discord.com','discord.com@evil.test'),
                    'https://[invalid', ''):
            with self.subTest(url=url), self.assertRaises(mw.WatchError):
                mw.webhook_identity(url)

    def test_unconfirmed_discord_response_fails(self):
        for response in ({}, {'id':None}, {'id':123}, []):
            http = Mock()
            http.json.return_value = response
            with self.assertRaises(mw.WatchError):
                mw.send_discord(http, WEBHOOK, 'test')

    def test_dry_run_no_network_or_state_write(self):
        with patch.object(mw, 'HTTP') as http, patch.object(mw, 'GitHubState') as store:
            output = io.StringIO()
            with redirect_stdout(output):
                result = mw.main(['dry-run', '--fixture', str(FIXTURE), '--now', mw.stamp(NOW)])
            self.assertEqual(result, 0)
            self.assertEqual(len(json.loads(output.getvalue())['notices']), 1)
            http.return_value.json.assert_not_called()
            store.assert_not_called()

    def test_read_only_history_dry_run(self):
        with patch.object(mw, 'GitHubState') as store, patch.object(mw, 'fetch_posts', return_value=[EXAMPLE]):
            store.return_value.load.return_value = state()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(mw.main(['dry-run','--state','github','--now',mw.stamp(NOW)]),0)
            store.return_value.save.assert_not_called()
            store.return_value.initialize.assert_not_called()

    def test_fetch_failure_never_advances_state_or_sends(self):
        with patch.object(mw, 'GitHubState') as store, patch.object(mw, 'send_discord') as send:
            store.return_value.load.return_value = state()
            with patch.object(mw, 'fetch_posts', side_effect=mw.WatchError('fetch failed')):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(mw.main(['notify']), 1)
            store.return_value.save.assert_not_called()
            send.assert_not_called()

    def test_exhausted_source_retries_never_reserve_or_send(self):
        http = Mock()
        http.json.side_effect = mw.RemoteError(404)
        with patch.object(mw,'HTTP',return_value=http), patch.object(mw,'GitHubState') as store:
            store.return_value.load.return_value = state()
            with patch.object(mw,'send_discord') as send, patch.object(mw.time,'sleep'):
                output = io.StringIO()
                with redirect_stderr(output):
                    self.assertEqual(mw.main(['notify']),1)
                self.assertIn('[source retrieval]',output.getvalue())
                store.return_value.save.assert_not_called()
                send.assert_not_called()
                self.assertEqual(http.json.call_count,mw.SOURCE_ATTEMPTS)
                self.assertEqual(http.json.call_count,5)

    def test_notify_rejects_fixture_and_time_override(self):
        for options in (['--fixture',str(FIXTURE)], ['--now',mw.stamp(NOW)], ['--state','github']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                mw.main(['notify']+options)


if __name__ == '__main__':
    unittest.main()
