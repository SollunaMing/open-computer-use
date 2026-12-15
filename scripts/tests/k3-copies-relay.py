#!/usr/bin/env python3
"""Limited board-to-local-model endpoint for the synthetic copies task."""

import argparse
import http.client
import http.server
import ipaddress
import json
from time import monotonic, monotonic_ns

from labwc_copies_fixture import ALLOWED, ocr_process, parse_plan, plan_copy
from labwc_local_choice import LABELS, OPTIONS, LocalChoice, RejectedChoice, _decode, candidates

import struct
import subprocess


INSTRUCTION = 'Copy file1 into each of dir1, dir2 and dir3. Keep the original.'
MODEL = 'qwen2.5:0.5b'
ROUTE = '/v1/copies'
ORDER_ROUTE = '/v1/order-choice'
PROFIT_ROUTE = '/v1/profit-plan'
TOTALS_ROUTE = '/v1/totals-plan'
INVOICE_ROUTE = '/v1/invoice-plan'
SORT_ROUTE = '/v1/sort-plan'
RENAME_ROUTE = '/v1/rename-plan'
PHOTOS_ROUTE = '/v1/photos-plan'
EXPORT_ROUTE = '/v1/export-plan'
BOOKMARK_ROUTE = '/v1/bookmark-plan'
UNICODE_ROUTE = '/v1/unicode-plan'
LIMIT = 512
EXPORT_OBSERVATION_LIMIT = 2048


def plan_labels(data):
    request = _decode(data)
    if set(request) != {'task', 'labels'} or request['task'] != 'copies':
        raise RejectedChoice('invalid copy request')
    names = request['labels']
    if (type(names) is not list or len(names) != len(ALLOWED)
            or any(type(name) is not str or name not in ALLOWED for name in names)
            or set(names) != ALLOWED):
        raise RejectedChoice('invalid OCR labels')
    return tuple(names)


def address(value):
    target = ipaddress.IPv4Address(value)
    if not target.is_private or target.is_unspecified or target.is_multicast:
        raise ValueError('requires a specific private IPv4 address')
    return str(target)


def order_request(data):
    req = _decode(data)
    if set(req) != {'target', 'labels'} or req['target'] not in LABELS:
        raise RejectedChoice('invalid order choice request')
    labels = req['labels']
    if (type(labels) is not list or len(labels) != len(LABELS)
            or any(type(label) is not str or label not in LABELS for label in labels)
            or len(set(labels)) != len(LABELS)):
        raise RejectedChoice('invalid order choice labels')
    return req['target'], labels


def order_choice(data):
    reply = _decode(data)
    if set(reply) != {'choice'} or reply['choice'] not in tuple(OPTIONS):
        raise RejectedChoice('invalid order choice response')
    return reply['choice']


class OrderRelay:
    model = MODEL

    def __init__(self, host, port, ocr_root):
        self.host = address(host)
        if not 1 <= port <= 65535:
            raise ValueError('invalid relay port')
        self.port = port
        self.ocr_root = ocr_root
        self.inference_ms = []

    def decide(self, target, png):
        width, height = struct.unpack_from('>II', png, 16)
        if not 0 < width * height <= 2 * 1024 * 1024:
            raise RejectedChoice('unexpected order fixture size')
        command, env = ocr_process(self.ocr_root)
        output = subprocess.run([command, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                                input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, timeout=12, check=True).stdout
        labels = candidates(output.decode('utf-8'), width, height)
        return self.select(target, labels)

    def select(self, target, labels):
        body = json.dumps({'target': target, 'labels': [item[0] for item in labels]})
        order_request(body)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=68)
        start = monotonic_ns()
        try:
            conn.request('POST', ORDER_ROUTE, body, {'Content-Type': 'application/json'})
            reply = conn.getresponse()
            if reply.status != 200:
                raise RejectedChoice(f'order relay rejected request: {reply.status}')
            data = reply.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise RejectedChoice('oversized order choice reply')
            choice = order_choice(data)
        except (OSError, http.client.HTTPException) as error:
            raise RejectedChoice('order relay not available') from error
        finally:
            self.inference_ms.append((monotonic_ns() - start) // 1_000_000)
            conn.close()
        _, x, y = labels[OPTIONS.index(choice)]
        return {'tool': 'click', 'x': x, 'y': y}


class CopiesRelay:
    model = MODEL

    def __init__(self, host, port):
        self.host = address(host)
        if not 1 <= port <= 65535:
            raise ValueError('invalid relay port')
        self.port = port
        self.inference_ms = []

    def plan(self, instruction, names):
        if instruction != INSTRUCTION:
            raise RejectedChoice('relay does not serve this instruction')
        body = json.dumps({'task': 'copies', 'labels': list(names)})
        labels = plan_labels(body)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=68)
        start = monotonic_ns()
        try:
            conn.request('POST', ROUTE, body, {'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise RejectedChoice(f'copies relay rejected request: {response.status}')
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise RejectedChoice('oversized copies relay response')
            return parse_plan(data, labels)
        except (OSError, http.client.HTTPException) as error:
            raise RejectedChoice('copies relay not available') from error
        finally:
            self.inference_ms.append((monotonic_ns() - start) // 1_000_000)
            conn.close()


class ProfitRelay:
    model = MODEL
    route = PROFIT_ROUTE
    timeout = 68
    request_limit = LIMIT

    def __init__(self, host, port, ocr_root):
        self.host = address(host)
        if not 1 <= port <= 65535:
            raise ValueError('invalid relay port')
        self.port = port
        self.ocr_root = ocr_root
        self.inference_ms = []
        self.ocr_checks = []

    def decide(self, png):
        from labwc_profit_policy import observe_headers, profit_plan, profit_request

        headers = observe_headers(png, self.ocr_root, diagnostics=self.ocr_checks)
        return self.request({'task': 'profit', 'headers': headers}, profit_request, profit_plan)

    def request(self, observation, validate, parse):
        task = observation['task']
        body = json.dumps(observation)
        if len(body.encode('utf-8')) > self.request_limit:
            raise RejectedChoice(f'oversized {task} observation')
        validate(body)
        peer = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        start = monotonic_ns()
        try:
            peer.request('POST', self.route, body, {'Content-Type': 'application/json'})
            response = peer.getresponse()
            if response.status != 200:
                raise RejectedChoice(f'{task} relay rejected request: {response.status}')
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise RejectedChoice(f'oversized {task} plan response')
            return parse(data)
        except (OSError, http.client.HTTPException) as error:
            raise RejectedChoice(f'{task} relay not available') from error
        finally:
            self.inference_ms.append((monotonic_ns() - start) // 1_000_000)
            peer.close()


class TotalsRelay(ProfitRelay):
    route = TOTALS_ROUTE

    def decide(self, png):
        from labwc_totals_policy import observe_totals_headers, totals_plan, totals_request

        headers = observe_totals_headers(png, self.ocr_root, self.ocr_checks)
        return self.request({'task': 'totals', 'headers': headers}, totals_request, totals_plan)


class InvoiceRelay(ProfitRelay):
    route = INVOICE_ROUTE

    def decide(self, observation):
        from labwc_invoice_policy import invoice_plan, invoice_request

        return self.request(observation, invoice_request, invoice_plan)


class SortRelay(ProfitRelay):
    route = SORT_ROUTE

    def decide(self, png):
        from labwc_sort_policy import observe_sort_headers, sort_plan, sort_request

        headers = observe_sort_headers(png, self.ocr_root, self.ocr_checks)
        return self.request({'task': 'sort', 'headers': headers}, sort_request, sort_plan)


class RenameRelay(ProfitRelay):
    route = RENAME_ROUTE

    def decide(self, entries):
        from labwc_rename_policy import rename_plan, rename_request

        return self.request({'task': 'rename', 'entries': entries}, rename_request, rename_plan)


class PhotosRelay(ProfitRelay):
    route = PHOTOS_ROUTE
    timeout = 105

    def __init__(self, host, port, ocr_root, model=MODEL):
        super().__init__(host, port, ocr_root)
        self.model = model

    def decide(self, entries):
        from labwc_photos_policy import photos_plan, photos_request

        return self.request({'task': 'photos', 'entries': entries}, photos_request,
                            lambda data: photos_plan(data, entries))


class ExportRelay(ProfitRelay):
    route = EXPORT_ROUTE
    request_limit = EXPORT_OBSERVATION_LIMIT

    def __init__(self, host, port, model=MODEL):
        super().__init__(host, port, None)
        self.model = model

    def decide(self, labels):
        from labwc_export_policy import export_plan, export_request

        return self.request({'task': 'export', 'labels': labels}, export_request,
                            lambda data: export_plan(data, labels))


class BookmarkRelay(ProfitRelay):
    route = BOOKMARK_ROUTE

    def decide(self, task, labels):
        from labwc_bookmark_policy import bookmark_plan, bookmark_request

        return self.request({'task': task, 'labels': labels}, bookmark_request,
                            lambda data: bookmark_plan(data, labels))


class UnicodeRelay(ProfitRelay):
    route = UNICODE_ROUTE

    def decide(self):
        from labwc_unicode_policy import LABELS, unicode_plan, unicode_request

        return self.request({'task': 'unicode', 'labels': list(LABELS)}, unicode_request, unicode_plan)


class RelayServer(http.server.HTTPServer):
    def __init__(self, bind, peer, requests, planner, *, handler=None):
        super().__init__(bind, handler or Handler)
        self.peer = peer
        self.remaining = requests
        self.planner = planner

    def verify_request(self, sock, peer):
        sock.settimeout(5)
        return peer[0] == self.peer


class Handler(http.server.BaseHTTPRequestHandler):
    route = ROUTE
    request_limit = LIMIT

    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != self.route or self.headers.get('Content-Type') != 'application/json':
            self.send_error(404)
            return
        size = self.headers.get('Content-Length', '')
        if (self.headers.get('Transfer-Encoding') is not None or len(self.headers.get_all('Content-Length', [])) != 1
                or not size.isascii() or not size.isdecimal() or len(size) > len(str(self.request_limit))
                or not 0 < int(size) <= self.request_limit):
            self.send_error(400)
            return
        try:
            labels = self.validate_request(self.rfile.read(int(size)))
        except (OSError, RejectedChoice):
            self.send_error(400)
            return
        if self.server.remaining <= 0:
            self.send_error(429)
            return
        self.server.remaining -= 1
        try:
            body = self.plan_reply(labels)
        except (OSError, RejectedChoice, ValueError, TypeError):
            self.send_error(502)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            return

    validate_request = staticmethod(plan_labels)

    def plan_reply(self, labels):
        source, destinations = self.server.planner(labels)
        body = json.dumps({'source': source, 'destinations': destinations}).encode()
        parse_plan(body, labels)
        return body


class OrderHandler(Handler):
    route = ORDER_ROUTE
    validate_request = staticmethod(order_request)

    def plan_reply(self, request):
        body = json.dumps({'choice': self.server.planner(*request)}).encode()
        order_choice(body)
        return body


class ProfitHandler(Handler):
    route = PROFIT_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_profit_policy import profit_request
        return profit_request(data)

    def plan_reply(self, headers):
        from labwc_profit_policy import profit_plan
        body = json.dumps(self.server.planner(headers)).encode()
        profit_plan(body)
        return body


class TotalsHandler(Handler):
    route = TOTALS_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_totals_policy import totals_request
        return totals_request(data)

    def plan_reply(self, headers):
        from labwc_totals_policy import totals_plan
        body = json.dumps(self.server.planner(headers)).encode()
        totals_plan(body)
        return body


class InvoiceHandler(Handler):
    route = INVOICE_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_invoice_policy import invoice_request
        return invoice_request(data)

    def plan_reply(self, observation):
        from labwc_invoice_policy import invoice_plan
        body = json.dumps(self.server.planner(observation)).encode()
        invoice_plan(body)
        return body


class SortHandler(Handler):
    route = SORT_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_sort_policy import sort_request
        return sort_request(data)

    def plan_reply(self, headers):
        from labwc_sort_policy import sort_plan
        body = json.dumps(self.server.planner(headers)).encode()
        sort_plan(body)
        return body


class RenameHandler(Handler):
    route = RENAME_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_rename_policy import rename_request

        return rename_request(data)

    def plan_reply(self, entries):
        from labwc_rename_policy import rename_plan

        body = json.dumps(self.server.planner(entries)).encode()
        rename_plan(body)
        return body


class PhotosHandler(Handler):
    route = PHOTOS_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_photos_policy import photos_request

        return photos_request(data)

    def plan_reply(self, observation):
        from labwc_photos_policy import photos_plan

        body = json.dumps(self.server.planner(observation)).encode()
        photos_plan(body, observation['entries'])
        return body


class ExportHandler(Handler):
    route = EXPORT_ROUTE
    request_limit = EXPORT_OBSERVATION_LIMIT

    @staticmethod
    def validate_request(data):
        from labwc_export_policy import export_request

        return export_request(data)

    def plan_reply(self, observation):
        from labwc_export_policy import export_plan

        body = json.dumps(self.server.planner(observation)).encode()
        export_plan(body, observation['labels'])
        return body


class BookmarkHandler(Handler):
    route = BOOKMARK_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_bookmark_policy import bookmark_request

        return bookmark_request(data)

    def plan_reply(self, observation):
        from labwc_bookmark_policy import bookmark_plan

        body = json.dumps(self.server.planner(observation)).encode()
        bookmark_plan(body, observation['labels'])
        return body


class UnicodeHandler(Handler):
    route = UNICODE_ROUTE

    @staticmethod
    def validate_request(data):
        from labwc_unicode_policy import unicode_request

        return unicode_request(data)

    def plan_reply(self, observation):
        from labwc_unicode_policy import unicode_plan

        body = json.dumps(self.server.planner(observation)).encode()
        unicode_plan(body)
        return body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=address, required=True)
    parser.add_argument('--peer', type=address, required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--requests', type=int, default=3)
    parser.add_argument('--seconds', type=int, default=180)
    tasks = ('copies', 'order', 'profit', 'totals', 'invoice', 'sort', 'rename', 'photos', 'export', 'bookmark', 'unicode')
    parser.add_argument('--task', choices=tasks, default='copies')
    parser.add_argument('--model', default=MODEL, help='explicit local model tag for photos or export')
    args = parser.parse_args()
    if args.model != MODEL and args.task not in ('photos', 'export'):
        parser.error('model selection is available for photos and export only')
    if not 1024 <= args.port <= 65535 or not 1 <= args.requests <= 12 or not 1 <= args.seconds <= 900:
        parser.error('invalid port, request count or serving duration')
    policy = LocalChoice(args.model)
    if args.task == 'order':
        handler, planner = OrderHandler, policy.choose_letter
    elif args.task not in ('copies', 'order'):
        if args.task == 'profit':
            from labwc_profit_policy import model_profit_plan as model_plan
            handler = ProfitHandler
        elif args.task == 'totals':
            from labwc_totals_policy import model_totals_plan as model_plan
            handler = TotalsHandler
        elif args.task == 'invoice':
            from labwc_invoice_policy import model_invoice_plan as model_plan
            handler = InvoiceHandler
        elif args.task == 'sort':
            from labwc_sort_policy import model_sort_plan as model_plan
            handler = SortHandler
        elif args.task == 'rename':
            from labwc_rename_policy import model_rename_plan as model_plan
            handler = RenameHandler
        elif args.task == 'photos':
            from labwc_photos_policy import model_photos_plan as model_plan
            handler = PhotosHandler
        elif args.task == 'export':
            from labwc_export_policy import model_export_plan as model_plan
            handler = ExportHandler
        elif args.task == 'bookmark':
            from labwc_bookmark_policy import model_bookmark_plan as model_plan
            handler = BookmarkHandler
        else:
            from labwc_unicode_policy import model_unicode_plan as model_plan
            handler = UnicodeHandler

        def planner(headers):
            start = monotonic_ns()
            try:
                return model_plan(policy.model, headers)
            finally:
                policy.inference_ms.append((monotonic_ns() - start) // 1_000_000)
    else:
        handler = Handler
        planner = lambda labels: plan_copy(policy, INSTRUCTION, labels)
    with RelayServer((args.host, args.port), args.peer, args.requests, planner, handler=handler) as server:
        end = monotonic() + args.seconds
        print(f'{args.task} relay ready', flush=True)
        while server.remaining and (remaining := end - monotonic()) > 0:
            server.timeout = min(remaining, 2)
            server.handle_request()
    print(f'{args.task} relay closed after {len(policy.inference_ms)} local model requests', flush=True)


if __name__ == '__main__':
    main()
