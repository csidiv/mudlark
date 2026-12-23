#include <archive.h>
#include <archive_entry.h>
#include <openssl/evp.h>

#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <clocale>
#include <iostream>
#include <memory>
#include <string>
#include <string_view>
#include <stdexcept>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

using Archive = std::unique_ptr<archive, decltype(&archive_read_free)>;
using Digest = std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)>;

constexpr std::size_t chunk_bytes = 1024 * 1024;
constexpr std::uint64_t max_bytes = 8ULL * 1024 * 1024 * 1024;
constexpr std::size_t max_entries = 4096;
constexpr std::size_t max_name_bytes = 4096;

struct File {
  int fd;

  explicit File(const char* path)
    : fd(open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)) {
    if(fd < 0)
      throw std::runtime_error("could not open delivery");
  }

  ~File() {
    close(fd);
  }

      File(const File&) = delete;
      File& operator=(const File&) = delete;
};

void require(bool condition, const char* message) {
  if(!condition)
    throw std::runtime_error(message);
}

std::string hex_digest(const unsigned char* bytes, unsigned int size) {
  constexpr char digits[] = "0123456789abcdef";

  std::string text(size * 2, '0');

  for(unsigned int i = 0; i < size; ++i) {
    text[2 * i] = digits[bytes[i] >> 4];
    text[2 * i + 1] = digits[bytes[i] & 15];
  }

  return text;
}

std::string quote(std::string_view value) {
  constexpr char digits[] = "0123456789abcdef";

  std::string text;
  text.reserve(value.size() + 2);
  text += '"';

  for(unsigned char c : value) {
    if(c == '"' || c == '\\') {
      text += '\\';
      text += static_cast<char>(c);
    } else if(c < 32 || c == 127) {
      text += "\\u00";
      text += digits[c >> 4];
      text += digits[c & 15];
    } else {
      text += static_cast<char>(c);
    }
  }

  text += '"';

  return text;
}

void inspect(const char* path) {
  File file(path);

  struct stat info {};

  require(fstat(file.fd, &info) == 0, "could not stat delivery");
  require(S_ISREG(info.st_mode), "expected a regular file");

  Archive reader(archive_read_new(), archive_read_free);
  Digest digest(EVP_MD_CTX_new(), EVP_MD_CTX_free);

  require(reader != nullptr, "archive allocation failed");
  require(digest != nullptr, "digest allocation failed");

  require(
    archive_read_support_format_zip(reader.get()) == ARCHIVE_OK,
    "zip support unavailable"
  );

  require(
    archive_read_open_fd(reader.get(), file.fd, chunk_bytes) == ARCHIVE_OK,
    "could not read zip"
  );

  auto buffer = std::make_unique<unsigned char[]>(chunk_bytes);

  std::uint64_t total = 0;
  std::size_t index = 0;
  std::size_t files = 0;

  archive_entry* entry = nullptr;

  while(true) {
    const int status = archive_read_next_header(reader.get(), &entry);

    if(status == ARCHIVE_EOF)
      break;

    require(status == ARCHIVE_OK, "invalid archive_header");
    require(index < max_entries, "too many archive entries");

    const auto ordinal = index++;

    if(archive_entry_filetype(entry) == AE_IFDIR) {
      require (
        archive_read_data_skip(reader.get()) == ARCHIVE_OK,
        "could not skip directory"
      );

      continue;
    }

    require(
      archive_entry_filetype(entry) == AE_IFREG,
      "unsupported archive member"
    );

    require(
      archive_entry_symlink(entry) == nullptr &&
      archive_entry_hardlink(entry) == nullptr,
      "linked archive member"
    );

    const char* raw_name = archive_entry_pathname_utf8(entry);

    require(raw_name != nullptr, "invalid member name");

    const std::string_view name(raw_name);

    require(
      !name.empty() && name.size() <= max_name_bytes,
      "member name outside budget"
    );

    if(archive_entry_size_is_set(entry)) {
      const auto declared = archive_entry_size(entry);

      require(declared >= 0,"negative member size");

      require(
        static_cast<std::uint64_t>(declared) <= max_bytes - total,
        "declared size outside budget"
      );
    }

    require(
      EVP_DigestInit_ex(digest.get(), EVP_sha256(), nullptr) == 1,
      "digest initialisation failed"
    );

    std::uint64_t size = 0;

    while(true) {
      const auto count = archive_read_data(
        reader.get(),
        buffer.get(),
        chunk_bytes
      );

      if(count == 0)
        break;

      require(count > 0, "member read failed");

      const auto n = static_cast<std::uint64_t>(count);

      require(n <= max_bytes - total, "expanded archive outside budget");

      require(
        EVP_DigestUpdate(
          digest.get(),
          buffer.get(),
          static_cast<std::size_t>(count)
        ) == 1,
        "digest update failed"
      );

      size += n;
      total += n;
    }

    if(archive_entry_size_is_set(entry))
      require(
        size == static_cast<std::uint64_t>(archive_entry_size(entry)),
        "member size mismatch"
      );

    std::array<unsigned char, EVP_MAX_MD_SIZE> hash {};
    unsigned int length = 0;

    require(
      EVP_DigestFinal_ex(digest.get(), hash.data(), &length) == 1,
      "digest finalisation failed"
    );

    std::cout
        <<"{\"index\":" << ordinal
        <<",\"name\":" << quote(name)
        <<",\"byte_size\":" << size
        <<",\"digest\":\"" << hex_digest(hash.data(), length)
        <<"\"}\n";

    require(std::cout.good(), "output failed");

    ++files;
  }

  require(
    archive_read_close(reader.get()) == ARCHIVE_OK,
    "archive close failed"
  );

  require(files > 0, "no regular members");

  std::cout.flush();

  require(std::cout.good(), "output failed");
}

int main(int argc, char** argv) {
  std::setlocale(LC_CTYPE, "");

  if(argc != 2) {
    std::cerr << "usage: mudlark-probe <delivery>\n";
    return 2;
  }

  try {
    inspect(argv[1]);
    return 0;
  } catch(const std::exception& error) {
      std::cerr << error.what() << '\n';
      return 1;
  }
}
