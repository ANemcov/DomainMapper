import argparse
import ipaddress


def parse_route_line(line):
    """'ip route CIDR IFACE auto !COMMENT' -> (network, iface, auto, comment)."""
    line = line.strip()
    if not line or not line.startswith('ip route '):
        return None
    parts = line.split(None, 5)
    if len(parts) < 3:
        return None
    cidr = parts[2]
    iface = parts[3] if len(parts) > 3 else ''
    auto = parts[4] if len(parts) > 4 else ''
    comment = parts[5] if len(parts) > 5 else ''
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return None
    return network, iface, auto, comment


def merge_routes(files):
    groups = {}
    per_file_counts = []

    for filepath in files:
        count = 0
        with open(filepath, 'r', encoding='utf-8-sig') as f:
            for line in f:
                result = parse_route_line(line)
                if result:
                    count += 1
                    net, iface, auto, comment = result
                    key = (net.version, iface, auto)
                    groups.setdefault(key, {}).setdefault(net, comment)
        if not count:
            raise ValueError(f"В файле {filepath} нет маршрутов")
        per_file_counts.append((filepath, count))

    merged = []
    for (_, iface, auto), routes in groups.items():
        originals = iter(sorted(routes, key=lambda n: (int(n.network_address), n.prefixlen)))
        original = next(originals, None)
        for net in ipaddress.collapse_addresses(routes):
            comments = []
            while original is not None and original.network_address <= net.broadcast_address:
                for label in routes[original].lstrip('!').split(','):
                    if label and label not in comments:
                        comments.append(label)
                original = next(originals, None)
            comment = '!' + ','.join(comments) if comments else ''
            merged.append((net, (iface, auto, comment)))

    merged.sort(key=lambda item: (
        item[0].version, int(item[0].network_address), item[0].prefixlen, item[1]
    ))
    return merged, per_file_counts


def read_exclusions(filepath, nameserver=None):
    exclusions = set()
    domains = set()
    with open(filepath, encoding='utf-8-sig') as source:
        for line_number, raw in enumerate(source, 1):
            fields = raw.partition('#')[0].split()
            if not fields:
                continue
            if len(fields) == 2 and fields[0] == 'domain':
                domains.add(fields[1])
                continue
            try:
                if len(fields) != 1:
                    raise ValueError()
                exclusions.add(ipaddress.ip_network(fields[0]))
            except ValueError as error:
                raise ValueError(f'{filepath}:{line_number}: ожидается CIDR или domain <имя>') from error

    if not exclusions and not domains:
        raise ValueError(f'В файле {filepath} нет исключений')
    if domains:
        from dns.exception import DNSException
        from dns.resolver import Resolver

        resolver = Resolver(configure=nameserver is None)
        if nameserver:
            resolver.nameservers = [nameserver]
        for domain in sorted(domains):
            try:
                answers = resolver.resolve(domain, 'A', search=False, lifetime=5)
                exclusions.update(ipaddress.IPv4Network(answer.address) for answer in answers)
            except DNSException as error:
                raise ValueError(f'Не удалось получить IPv4 для исключения {domain}: {error}') from error
    return exclusions


def subtract_exclusions(routes, exclusions):
    result = []
    for network, metadata in routes:
        remaining = [network]
        for excluded in exclusions:
            if network.version != excluded.version or not network.overlaps(excluded):
                continue
            next_remaining = []
            for subnet in remaining:
                if not subnet.overlaps(excluded):
                    next_remaining.append(subnet)
                elif not subnet.subnet_of(excluded):
                    next_remaining.extend(subnet.address_exclude(excluded))
            remaining = next_remaining
        result.extend((subnet, metadata) for subnet in sorted(remaining))
    if any(network.overlaps(excluded) for network, _ in result for excluded in exclusions):
        raise ValueError('Итоговые маршруты пересекаются с исключениями')
    return result


def main():
    parser = argparse.ArgumentParser(
        description='Объединяет файлы маршрутов Keenetic, убирает дубли и объединяет подсети без лишних адресов.'
    )
    parser.add_argument('files', nargs='+', help='Входные файлы маршрутов')
    parser.add_argument('-o', '--output', default='merged-routes.txt',
                        help='Выходной файл (по умолчанию: merged-routes.txt)')
    parser.add_argument('--exclude-file', help='Файл исключений: CIDR или domain <имя> на строку')
    parser.add_argument('--exclude-dns', help='DNS-сервер для доменных исключений')
    args = parser.parse_args()

    try:
        routes, per_file_counts = merge_routes(args.files)
        merged_count = len(routes)
        if args.exclude_file:
            exclusions = read_exclusions(args.exclude_file, args.exclude_dns)
            routes = subtract_exclusions(routes, exclusions)
            if not routes:
                raise ValueError('После вычитания исключений не осталось маршрутов')
    except (OSError, ValueError) as e:
        parser.exit(1, f"Ошибка объединения: {e}\n")

    total_before = sum(c for _, c in per_file_counts)
    print("Входные файлы:")
    for filepath, count in per_file_counts:
        print(f"  {filepath}: {count} записей")
    print(f"  Итого: {total_before} записей\n")

    with open(args.output, 'w', encoding='utf-8') as f:
        for net, (iface, auto, comment) in routes:
            parts = ['ip route', str(net), iface, auto, comment]
            f.write(' '.join(p for p in parts if p) + '\n')

    print(f"Результат: {len(routes)} записей → {args.output}")
    print(f"Удалено при объединении: {total_before - merged_count} записей")
    if args.exclude_file:
        print(f"Записей после вычитания исключений: {merged_count} → {len(routes)}")


if __name__ == '__main__':
    main()
