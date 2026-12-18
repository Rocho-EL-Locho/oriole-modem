// SPDX-License-Identifier: GPL-2.0
/*
 * libprop.so - Android's property service in miniature, via LD_PRELOAD for cbd, rfsd
 * and later libsitril (telephony M.2). Without init there is no
 * property_service; the modem programs use it to talk to each other, though:
 * cbd tells rfsd the path of the firmware (vendor.modem.bin.path), rfsd reports
 * "NV checked" (vendor.ril.cbd.rfs_check_done). If that is missing, rfsd DELETES the EFS
 * files ("Going to clear EFS for FDR case").
 *
 * One file per property under /data/props, replaced atomically. Overrides the
 * property_* functions from libcutils and __system_property_get/_set/_read from
 * libc. Reports every set on stderr.
 *
 * Build: see build-libprop.sh (without the NDK, against an empty libc stub).
 */
typedef unsigned long size_t;
typedef long ssize_t;
#define PROP_MAX 92
#define O_RDONLY 0
#define O_WRONLY 1
#define O_CREAT 0100
#define O_TRUNC 01000
#define O_CLOEXEC 02000000

int open(const char *, int, ...);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
int close(int);
int rename(const char *, const char *);
int getpid(void);

static size_t length(const char *s)
{
	size_t n = 0;

	while (s[n])
		n++;
	return n;
}

static char *append(char *z, const char *s, const char *end)
{
	while (*s && z < end - 1)
		*z++ = *s++;
	*z = 0;
	return z;
}

static int prop_path(char *b, size_t n, const char *key, const char *suffix)
{
	char *z = append(b, "/data/props/", b + n);
	const char *k;

	for (k = key; *k; k++)	/* no "/", no leading dot */
		if (*k == '/' || (k == key && *k == '.'))
			return -1;
	z = append(z, key, b + n);
	append(z, suffix, b + n);
	return 0;
}

static int read_prop(const char *key, char *value)
{
	char p[256];
	ssize_t n;
	int fd;

	if (!key || prop_path(p, sizeof(p), key, ""))
		return -1;
	fd = open(p, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	n = read(fd, value, PROP_MAX - 1);
	close(fd);
	if (n < 0)
		return -1;
	while (n > 0 && value[n - 1] == '\n')
		n--;
	value[n] = 0;
	return n;
}

int property_set(const char *key, const char *value)
{
	char p[256], t[256], m[512], nr[16];
	unsigned int pid = getpid();
	char *z;
	int fd, i = sizeof(nr) - 1;

	if (!value)
		value = "";
	nr[i] = 0;
	do
		nr[--i] = '0' + pid % 10;
	while (pid /= 10);
	nr[--i] = '.';
	if (!key || prop_path(p, sizeof(p), key, "") || prop_path(t, sizeof(t), key, nr + i))
		return -1;
	fd = open(t, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
	if (fd < 0)
		return -1;
	write(fd, value, length(value));
	close(fd);
	if (rename(t, p))
		return -1;
	z = append(m, "prop ", m + sizeof(m));
	z = append(z, key, m + sizeof(m));
	z = append(z, " = ", m + sizeof(m));
	z = append(z, value, m + sizeof(m) - 1);
	z = append(z, "\n", m + sizeof(m));
	write(2, m, z - m);
	return 0;
}

int property_get(const char *key, char *value, const char *def)
{
	int n = read_prop(key, value);

	if (n > 0)
		return n;
	append(value, def ? def : "", value + PROP_MAX);
	return length(value);
}

static int equal(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

signed char property_get_bool(const char *key, signed char def)
{
	char w[PROP_MAX];

	if (read_prop(key, w) <= 0)
		return def;
	if (equal(w, "1") || equal(w, "y") || equal(w, "yes") || equal(w, "on") || equal(w, "true"))
		return 1;
	if (equal(w, "0") || equal(w, "n") || equal(w, "no") || equal(w, "off") || equal(w, "false"))
		return 0;
	return def;
}

long property_get_int64(const char *key, long def)
{
	char w[PROP_MAX], *p = w;
	int minus = 0;
	long v = 0;

	if (read_prop(key, w) <= 0)
		return def;
	if (*p == '-')
		minus = 1, p++;
	if (!*p)
		return def;
	for (; *p; p++) {
		if (*p < '0' || *p > '9')
			return def;
		v = v * 10 + *p - '0';
	}
	return minus ? -v : v;
}

int property_get_int32(const char *key, int def)
{
	return property_get_int64(key, def);
}

int __system_property_get(const char *key, char *value)
{
	int n = read_prop(key, value);

	if (n < 0)
		*value = 0, n = 0;
	return n;
}

int __system_property_set(const char *key, const char *value)
{
	return property_set(key, value);
}
