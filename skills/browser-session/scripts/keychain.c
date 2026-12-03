/* Narrow Keychain reader for browser-session. No cookies, passwords or keys are
 * written to normal output; the derived Chromium key has a dedicated pipe. */
#include <Security/Security.h>
#include <CommonCrypto/CommonKeyDerivation.h>
#include <CommonCrypto/CommonCryptoError.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

static const char service[] = "Yandex Safe Storage";
static const char account[] = "Yandex";

enum mode { AUTHORIZE, PROBE, KEY_FD };

static void secure_clear(void *buffer, size_t length) {
    volatile unsigned char *bytes = buffer;
    while (length--) *bytes++ = 0;
}

static int failure(const char *error, OSStatus status, bool noninteractive,
                   int exit_code) {
    fprintf(stderr,
            "{\"ok\":false,\"error\":\"%s\",\"osstatus\":%d,"
            "\"noninteractive\":%s}\n",
            error, (int)status, noninteractive ? "true" : "false");
    return exit_code;
}

static bool same_object(const struct stat *left, int fd) {
    struct stat right;
    return fstat(fd, &right) == 0 && left->st_dev == right.st_dev &&
           left->st_ino == right.st_ino;
}

static int output_fd(const char *argument) {
    if (!argument[0]) return -1;
    for (const char *p = argument; *p; ++p)
        if (*p < '0' || *p > '9') return -1;
    errno = 0;
    char *end = NULL;
    long number = strtol(argument, &end, 10);
    if (errno || *end || number < 3 || number > INT_MAX) return -1;
    int fd = (int)number;
    int flags = fcntl(fd, F_GETFL);
    struct stat metadata;
    if (flags < 0 || (flags & O_ACCMODE) != O_WRONLY ||
        fstat(fd, &metadata) != 0 || !S_ISFIFO(metadata.st_mode) ||
        isatty(fd) || same_object(&metadata, STDOUT_FILENO) ||
        same_object(&metadata, STDERR_FILENO)) return -1;
    return fd;
}

int main(int argc, char **argv) {
    enum mode mode;
    int fd = -1;
    if (argc == 2 && strcmp(argv[1], "--help") == 0) {
        puts("Usage: browser-session-keychain --authorize | --probe | --key-fd FD\n"
             "Fixed item: Yandex Safe Storage / Yandex.\n"
             "--authorize permits the system Keychain prompt; choose Always Allow "
             "yourself.\n--probe and --key-fd never permit a Keychain prompt.\n"
             "--key-fd requires a separate write-only pipe FD >= 3.");
        return 0;
    }
    if (argc == 2 && strcmp(argv[1], "--authorize") == 0) mode = AUTHORIZE;
    else if (argc == 2 && strcmp(argv[1], "--probe") == 0) mode = PROBE;
    else if (argc == 3 && strcmp(argv[1], "--key-fd") == 0) {
        mode = KEY_FD;
        fd = output_fd(argv[2]);
        if (fd < 0) return failure("invalid_fd", errSecParam, true, 2);
    } else return failure("invalid_arguments", errSecParam, true, 2);

    bool noninteractive = mode != AUTHORIZE;
    struct rlimit no_core = {0, 0};
    if (setrlimit(RLIMIT_CORE, &no_core) != 0)
        return failure("core_limit_failed", errSecInternalComponent,
                       noninteractive, 1);
    if (mode == KEY_FD && signal(SIGPIPE, SIG_IGN) == SIG_ERR)
        return failure("pipe_setup_failed", errSecInternalComponent, true, 1);

    Boolean original = false;
    OSStatus status = SecKeychainGetUserInteractionAllowed(&original);
    if (status != errSecSuccess)
        return failure("interaction_read_failed", status, noninteractive, 1);

    const char *error = "interaction_set_failed";
    status = SecKeychainSetUserInteractionAllowed(!noninteractive);
    void *secret = NULL;
    UInt32 secret_length = 0;
    unsigned char key[16] = {0};
    if (status == errSecSuccess) {
        error = "keychain_read_failed";
        status = SecKeychainFindGenericPassword(
            NULL, (UInt32)(sizeof(service) - 1), service,
            (UInt32)(sizeof(account) - 1), account, &secret_length, &secret, NULL);
        if (status == errSecSuccess && mode == KEY_FD) {
            if (CCKeyDerivationPBKDF(kCCPBKDF2, secret, secret_length,
                                    (const unsigned char *)"saltysalt", sizeof("saltysalt") - 1,
                                    kCCPRFHmacAlgSHA1, 1003, key,
                                    sizeof(key)) != kCCSuccess) {
                status = errSecDecode;
                error = "derivation_failed";
            }
        }
    }
    if (secret != NULL) {
        secure_clear(secret, secret_length);
        OSStatus free_status = SecKeychainItemFreeContent(NULL, secret);
        if (status == errSecSuccess && free_status != errSecSuccess) {
            status = free_status;
            error = "keychain_free_failed";
        }
    }
    /* Restore even if SetUserInteractionAllowed reported an error: no caller
     * inherits an interaction policy changed by this operation. */
    OSStatus restore_status = SecKeychainSetUserInteractionAllowed(original);
    if (status == errSecSuccess && restore_status != errSecSuccess) {
        status = restore_status;
        error = "interaction_restore_failed";
    }
    if (status != errSecSuccess) {
        secure_clear(key, sizeof(key));
        return failure(error, status, noninteractive, 1);
    }
    if (mode == KEY_FD) {
        ssize_t written;
        do { written = write(fd, key, sizeof(key)); }
        while (written < 0 && errno == EINTR);
        secure_clear(key, sizeof(key));
        if (written != (ssize_t)sizeof(key))
            return failure("pipe_write_failed", errSecIO, true, 1);
    } else {
        printf("{\"ok\":true,\"osstatus\":0,\"noninteractive\":%s}\n",
               noninteractive ? "true" : "false");
        secure_clear(key, sizeof(key));
    }
    return 0;
}
