<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-3 sm:p-6"
      @click.self="close"
    >
      <!-- Kartu dibatasi tinggi layar: header (tombol tutup) & footer tetap terlihat,
           hanya isi soal yang bergulir saat soal panjang. -->
      <div class="bg-white dark:bg-gray-900 rounded-xl shadow-xl w-full max-w-2xl flex flex-col max-h-[calc(100dvh-1.5rem)] sm:max-h-[calc(100dvh-3rem)] overflow-hidden">
        <!-- header -->
        <div class="shrink-0 flex items-start justify-between gap-3 px-5 py-4 border-b border-gray-200 dark:border-gray-700">
          <div class="min-w-0">
            <h3 class="font-semibold text-gray-800 dark:text-gray-100">Yuk, coba Latihan Adaptif: {{ sectionTitle }}</h3>
            <p class="text-xs text-gray-500 mt-0.5">
              Santai saja, tingkat soalnya mengikuti jawabanmu. Tidak perlu takut salah—setiap jawaban
              justru membantumu tahu mana yang sudah mantap dan mana yang mau kamu baca lagi.
            </p>
          </div>
          <button class="text-gray-400 hover:text-gray-600 shrink-0" @click="close" aria-label="Tutup">
            <Icon name="material-symbols:close" class="w-5 h-5" />
          </button>
        </div>

        <div class="flex-1 min-h-0 overflow-y-auto px-5 py-4">
          <div v-if="loading" class="text-center py-10 text-gray-500">
            <Icon name="mdi:loading" class="w-8 h-8 animate-spin mx-auto" />
          </div>

          <div v-else-if="loadError" class="rounded-lg bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 p-4">
            <p class="text-sm text-red-700 dark:text-red-300">{{ loadError }}</p>
          </div>

          <div v-else-if="!questions.length" class="text-center py-10">
            <Icon name="material-symbols:inbox" class="w-10 h-10 text-gray-300 mx-auto mb-2" />
            <p class="text-sm text-gray-600 dark:text-gray-300">{{ emptyMessage }}</p>
          </div>

          <template v-else>
            <!-- banner sesi adaptif -->
            <div
              v-if="session && session.basis_text"
              class="rounded-lg border border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-900/20 p-3 mb-4"
            >
              <p class="text-xs font-semibold text-indigo-700 dark:text-indigo-300 flex items-center gap-1">
                <Icon name="material-symbols:auto-awesome" class="w-4 h-4" />
                Soalnya dibuat mengikuti kamu
              </p>
              <p class="text-xs text-gray-700 dark:text-gray-300 mt-1" :title="session.basis_text">
                {{ friendlyBasis }}
              </p>
              <div v-if="session.target_level" class="flex flex-wrap gap-1 mt-2 text-[11px]">
                <span class="px-1.5 py-0.5 rounded bg-white/70 dark:bg-gray-800 text-gray-700 dark:text-gray-200">
                  Fokus latihanmu: {{ labelId(session.target_level) }}
                </span>
                <span class="px-1.5 py-0.5 rounded bg-white/70 dark:bg-gray-800 text-gray-600 dark:text-gray-300">
                  60% sesuai fokusmu · 30% pemanasan · 10% tantangan tambahan
                </span>
              </div>
              <p class="text-[11px] text-gray-500 dark:text-gray-400 mt-2" :title="session.note">
                {{ friendlyNote }}
              </p>
              <p
                v-if="session.focus_available && session.focus_text"
                class="text-[11px] text-indigo-600 dark:text-indigo-300 mt-1.5 flex items-start gap-1"
              >
                <Icon name="material-symbols:target" class="w-3.5 h-3.5 mt-0.5 shrink-0" />
                Sesi ini juga menyoroti soal yang paling sering terlewat, biar kamu bisa menaklukkannya.
              </p>
              <p
                v-if="session.exit_message"
                class="text-[11px] text-gray-600 dark:text-gray-300 mt-1.5 flex items-start gap-1"
                :title="session.exit_message"
              >
                <Icon name="material-symbols:flag" class="w-3.5 h-3.5 mt-0.5 shrink-0" />
                {{ friendlyExit }}
              </p>
              <p
                v-if="totalAvailable > questions.length"
                class="text-[11px] text-gray-500 dark:text-gray-400 mt-1.5 flex items-start gap-1"
              >
                <Icon name="material-symbols:view-carousel" class="w-3.5 h-3.5 mt-0.5 shrink-0" />
                Sesi ini menampilkan {{ questions.length }} dari {{ totalAvailable }} soal. Sisanya menunggu kamu di sesi berikutnya.
              </p>
            </div>

            <!-- question -->
            <div v-if="current && !finished">
              <div class="flex items-center gap-2 mb-2 text-xs text-gray-500">
                <span>Soal {{ index + 1 }} dari {{ questions.length }}</span>
                <span
                  v-if="current.difficulty"
                  class="px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800"
                  :title="current.difficulty_note || ''"
                >
                  {{ labelId(current.difficulty) }}<span
                    v-if="current.difficulty_basis === 'observed'"
                    class="text-green-600 dark:text-green-400"
                  > · terukur</span><span
                    v-else-if="current.difficulty_basis === 'declared'"
                    class="text-gray-400"
                  > · label guru</span>
                </span>
                <span class="px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800">{{ current.points }} poin</span>
              </div>
              <p class="text-sm font-medium text-gray-800 dark:text-gray-100 mb-3">
                {{ current.question_text }}
              </p>
              <img
                v-if="current.image_url"
                :src="current.image_url"
                alt="Ilustrasi soal"
                class="max-h-56 rounded-lg mb-3 border border-gray-200 dark:border-gray-700"
              />

              <div class="space-y-2">
                <button
                  v-for="opt in displayOptions"
                  :key="opt.order_index"
                  class="w-full text-left px-3 py-2.5 rounded-lg border text-sm transition disabled:cursor-default"
                  :class="optionClass(opt)"
                  :disabled="!!feedback"
                  @click="pick(opt.order_index)"
                >
                  <span class="flex items-start gap-2">
                    <Icon
                      v-if="feedback"
                      :name="optionIcon(opt)"
                      class="w-4 h-4 mt-0.5 shrink-0"
                    />
                    <span class="flex-1">
                      {{ opt.option_text }}
                      <span v-if="feedback && opt.feedback" class="block text-xs mt-1 opacity-80">
                        {{ opt.feedback }}
                      </span>
                    </span>
                  </span>
                </button>
              </div>

              <!-- feedback -->
              <div v-if="feedback" class="mt-4">
                <div
                  class="rounded-lg border p-3"
                  :class="feedback.is_correct
                    ? 'bg-green-50 dark:bg-green-900/20 border-green-200 dark:border-green-800'
                    : 'bg-amber-50 dark:bg-amber-900/20 border-amber-200 dark:border-amber-800'"
                >
                  <p class="text-sm font-semibold" :class="feedback.is_correct ? 'text-green-700 dark:text-green-400' : 'text-amber-700 dark:text-amber-400'">
                    {{ feedback.is_correct ? 'Mantap, benar!' : 'Belum tepat, tapi nggak apa-apa.' }}
                  </p>
                  <p v-if="feedback.misconception" class="text-xs text-gray-600 dark:text-gray-300 mt-1">
                    <span class="font-semibold">Bagian yang masih bikin bingung:</span> {{ feedback.misconception }}
                  </p>
                  <p v-if="feedback.explanation" class="text-xs text-gray-600 dark:text-gray-300 mt-1">
                    {{ feedback.explanation }}
                  </p>
                </div>
                <div class="mt-3 text-xs text-gray-500">
                  Sejauh ini {{ feedback.practice_answered }} soal kamu jawab, {{ feedback.practice_correct }} di antaranya tepat. Teruskan, ya!
                </div>
              </div>

              <div v-if="error" class="mt-3 text-xs text-red-600 dark:text-red-400">{{ error }}</div>
            </div>

            <!-- done -->
            <div v-else-if="finished" class="text-center py-8">
              <Icon name="material-symbols:task-alt" class="w-12 h-12 text-green-600 mx-auto mb-2" />
              <p class="text-sm font-semibold text-gray-800 dark:text-gray-100">Sesi latihan selesai — kerja bagus!</p>
              <p class="text-xs text-gray-500 mt-1">
                {{ summary.answered }} soal kamu kerjakan, {{ summary.correct }} di antaranya tepat.
              </p>
              <div
                v-if="exitNow"
                class="mt-3 rounded-lg border p-3 text-xs text-left"
                :class="exitNow.tone === 'good'
                  ? 'bg-green-50 border-green-200 text-green-700 dark:bg-green-900/20 dark:border-green-800 dark:text-green-300'
                  : exitNow.tone === 'warn'
                    ? 'bg-amber-50 border-amber-200 text-amber-700 dark:bg-amber-900/20 dark:border-amber-800 dark:text-amber-300'
                    : 'bg-gray-50 border-gray-200 text-gray-600 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-300'"
              >
                {{ exitNow.text }}
              </div>
              <div
                v-if="wrongQuestions.length"
                class="mt-4 text-left rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 p-3"
              >
                <p class="text-xs font-semibold text-amber-700 dark:text-amber-300">
                  {{ wrongQuestions.length }} soal ini masih bisa kamu taklukkan:
                </p>
                <ul class="mt-1.5 space-y-1">
                  <li
                    v-for="(wq, wi) in wrongQuestions"
                    :key="wi"
                    class="text-xs text-gray-600 dark:text-gray-300 flex items-start gap-1"
                  >
                    <Icon name="material-symbols:error" class="w-3.5 h-3.5 text-amber-600 mt-0.5 shrink-0" />
                    {{ wq }}
                  </li>
                </ul>
              </div>
              <p class="text-xs text-gray-400 mt-2">
                Hasil ini dipakai untuk melihat bagian yang sudah kuat dan yang ingin kamu ulang. Bukan nilai, ya.
              </p>
              <p
                v-if="liveHasMore"
                class="text-xs text-gray-500 mt-3"
              >
                Masih ada {{ liveRemaining }} soal yang belum kamu coba di bagian ini. Penasaran?
              </p>
              <div class="mt-4 flex items-center justify-center gap-2">
                <button class="bg-green-600 hover:bg-green-700 text-white px-4 py-2 rounded-lg text-sm" @click="restart">
                  {{ liveHasMore ? 'Coba sesi berikutnya' : 'Latihan lagi, yuk' }}
                </button>
                <button class="border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-200 px-4 py-2 rounded-lg text-sm" @click="close">
                  Tutup
                </button>
              </div>
            </div>
          </template>
        </div>

        <!-- footer nav -->
        <div v-if="!loading && !loadError && questions.length && !finished" class="shrink-0 flex items-center justify-between gap-2 px-5 py-3 border-t border-gray-200 dark:border-gray-700">
          <button
            class="border border-gray-300 dark:border-gray-600 px-3 py-2 rounded-lg text-sm disabled:opacity-30"
            :disabled="index === 0 || !!feedback"
            @click="index--"
          >
            Kembali
          </button>
          <button
            v-if="!feedback"
            class="bg-green-600 hover:bg-green-700 disabled:opacity-40 text-white px-4 py-2 rounded-lg text-sm"
            :disabled="selected === null || submitting"
            @click="submit"
          >
            {{ submitting ? 'Mengecek...' : 'Cek Jawaban' }}
          </button>
          <button
            v-else
            class="bg-green-600 hover:bg-green-700 text-white px-4 py-2 rounded-lg text-sm"
            @click="next"
          >
            {{ index + 1 >= questions.length ? 'Lihat Hasil' : 'Soal Berikutnya' }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
const props = defineProps({
  open: { type: Boolean, default: false },
  materialId: { type: [Number, String], required: true },
  sectionId: { type: [Number, String], default: null },
  sectionTitle: { type: String, default: '' },
});
const emit = defineEmits(["close", "answered"]);

const config = useRuntimeConfig();
const token = useCookie("access_token").value;
const toast = useToast();

const questions = ref([]);
const session = ref(null);
const emptyMessage = ref("Bagian ini belum punya soal latihan dari guru. Sementara, baca materinya dulu, ya.");
const index = ref(0);
const selected = ref(null);
const feedback = ref(null);
const loading = ref(false);
const submitting = ref(false);
const loadError = ref("");
const error = ref("");
const summary = ref({ answered: 0, correct: 0 });
// Ukuran jendela sesi: berapa dari total soal bagian ini yang ditampilkan
// sekaligus, plus apakah masih ada soal yang belum pernah dikerjakan.
const totalAvailable = ref(0);
const liveHasMore = ref(false);
const liveRemaining = ref(0);
// Tahap 2: status "selesai sesi" + jejak jawaban sesi ini untuk ringkasan
// klien (daftar soal yang masih keliru). Dihitung di sisi klien dari respons
// jawaban yang sudah diterima - tidak ada endpoint agregat baru.
const finished = ref(false);
const feedbacks = ref([]);
const wrongQuestions = computed(() =>
  feedbacks.value.filter((f) => !f.ok).map((f) => f.text)
);

// Kalimat ramah untuk siswa. Angka dan aturan tetap diambil dari data server;
// teks mentahnya disimpan di atribut title supaya tetap bisa diperiksa.
const friendlyBasis = computed(() => {
  const s = session.value;
  if (!s) return "";
  if (s.target_label) {
    return `Kami menyusun soalnya supaya pas dengan kamu sekarang: fokus di ${s.target_label.toLowerCase()}, ada soal pemanasan, dan sedikit tantangan biar kamu makin jago.`;
  }
  return "Soalnya disusun mengikuti jawabanmu, supaya kamu bisa belajar tanpa merasa kewalahan.";
});

const friendlyNote = computed(() =>
  "Soal yang muncul sudah disetujui gurumu, jadi kamu bisa belajar dengan tenang."
);

const friendlyExit = computed(() => {
  const s = session.value;
  const status = s?.exit_status;
  const p = s?.progress || {};
  if (status === "mastered") {
    return "Keren, bagian ini sudah kamu kuasai! Mau lanjut ke tantangan berikutnya?";
  }
  if (status === "in_progress") {
    return `Baru ${p.answered || 0} soal yang kamu jawab. Tidak perlu terburu-buru—yang penting tiap jawaban kamu pahami.`;
  }
  if (status === "needs_reinforcement") {
    return "Masih ada bagian yang bisa diperkuat. Coba lagi sebentar, ya—salah satu cara tercepat untuk benar-benar paham.";
  }
  return "Belum ada jawaban. Mulai dari soal pertama saja, pelan-pelan juga tidak apa-apa.";
});

// Status keluar sesi (Fase 3 lanjutan): dihitung dari agregat yang baru saja
// dikirim server (summary), memakai ambang yang sama dengan backend
// (session.pass_score / session.pass_min_sample). Tidak ada angka yang
// dikarang - bila belum ada jawaban, tidak ada klaim.
const exitNow = computed(() => {
  const answered = summary.value.answered || 0;
  const correct = summary.value.correct || 0;
  const pass = session.value?.pass_score ?? 75;
  const min = session.value?.pass_min_sample ?? 3;
  if (!answered) return null;
  const acc = Math.round((correct / answered) * 1000) / 10;
  if (answered < min) {
    return {
      tone: "neutral",
      text: `Baru ${answered} dari ${min} soal yang disarankan. Nggak apa-apa, lanjut saja sedikit lagi.`,
    };
  }
  if (acc >= pass) {
    const next = session.value?.next_level_label;
    return {
      tone: "good",
      text: next
        ? `Mantap, ${acc}% jawabanmu tepat! Bagian ini sudah kamu kuasai—berani coba tingkat ${next}?`
        : `Mantap, ${acc}% jawabanmu tepat! Ulangi besok supaya makin melekat, ya.`,
    };
  }
  return {
    tone: "warn",
    text: `${acc}% jawabanmu sudah tepat. Sedikit lagi menuju ${pass}%—coba sesi berikutnya, ya.`,
  };
});

const current = computed(() => questions.value[index.value] || null);

// Opsi yang ditampilkan = opsi soal dari respons pemuatan, digabung dengan
// kunci jawaban + feedback dari respons penilaian. Kunci jawaban sengaja tidak
// ikut saat soal dimuat (agar tidak bisa dibaca dari jaringan), jadi tanpa
// penggabungan ini `opt.is_correct` selalu kosong: ikon opsi yang benar ikut
// tampil sebagai silang dan feedback per-opsi tidak pernah muncul.
const displayOptions = computed(() => {
  const opts = current.value?.options || [];
  if (!feedback.value) return opts;
  const graded = Array.isArray(feedback.value.options) ? feedback.value.options : [];
  if (graded.length) {
    const byOrder = new Map(graded.map((o) => [o.order_index, o]));
    return opts.map((o) => ({ ...o, ...(byOrder.get(o.order_index) || {}) }));
  }
  return opts.map((o) => ({ ...o, is_correct: o.order_index === feedback.value.correct_option }));
});

// Kunci kanonik dari backend -> label Indonesia yang dibaca siswa.
const LABEL_ID = { easy: "mudah", medium: "sedang", hard: "sulit" };
const labelId = (value) => LABEL_ID[value] || value || "";

const optionClass = (opt) => {
  if (!feedback.value) {
    return selected.value === opt.order_index
      ? "border-green-500 bg-green-50 dark:bg-green-900/30 text-gray-800 dark:text-gray-100"
      : "border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 text-gray-700 dark:text-gray-200";
  }
  if (opt.is_correct) return "border-green-500 bg-green-50 dark:bg-green-900/30 text-green-800 dark:text-green-300";
  if (opt.order_index === selected.value)
    return "border-red-400 bg-red-50 dark:bg-red-900/30 text-red-700 dark:text-red-300";
  return "border-gray-200 dark:border-gray-700 text-gray-500 dark:text-gray-400 opacity-70";
};

const optionIcon = (opt) => {
  if (opt.is_correct) return "material-symbols:check-circle";
  if (opt.order_index === selected.value) return "material-symbols:cancel";
  return "material-symbols:radio-button-unchecked";
};

const pick = (orderIndex) => {
  if (feedback.value) return;
  selected.value = orderIndex;
  error.value = "";
};

const submit = async () => {
  if (selected.value === null || submitting.value) return;
  submitting.value = true;
  error.value = "";
  try {
    const res = await $fetch(
      `${config.public.backend}/api/student/practice/${props.materialId}/sections/${props.sectionId}/answer`,
      {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: { bank_question_id: current.value.id, selected_option: selected.value },
      }
    );
    feedback.value = res;
    feedbacks.value.push({ text: current.value.question_text, ok: res.is_correct });
    // Hitungan live: apakah masih ada soal yang belum pernah dikerjakan.
    liveHasMore.value = res.has_more === true;
    liveRemaining.value = Math.max((res.practice_total || 0) - (res.practice_seen || 0), 0);
    emit("answered", res);
  } catch (e) {
    error.value = (e && e.data && e.data.error) || "Jawaban tidak dapat dinilai.";
  } finally {
    submitting.value = false;
  }
};

const next = () => {
  if (index.value + 1 >= questions.value.length) {
    const last = feedback.value;
    summary.value = {
      answered: last ? last.practice_answered : 0,
      correct: last ? last.practice_correct : 0,
    };
    feedback.value = null;
    selected.value = null;
    finished.value = true;
    return;
  }
  index.value += 1;
  feedback.value = null;
  selected.value = null;
};

// Sesi baru: muat ulang dari server. Server menghitung fokus ulang dari
// jawaban yang barusan masuk, jadi urutan berikutnya lebih terarah.
const restart = () => {
  finished.value = false;
  feedbacks.value = [];
  load();
};

const load = async () => {
  if (!props.open || !props.sectionId) return;
  loading.value = true;
  loadError.value = "";
  error.value = "";
  index.value = 0;
  selected.value = null;
  feedback.value = null;
  finished.value = false;
  feedbacks.value = [];
  try {
    const res = await $fetch(
      `${config.public.backend}/api/student/practice/${props.materialId}/sections/${props.sectionId}`,
      { headers: { Authorization: `Bearer ${token}` } }
    );
    questions.value = res.questions || [];
    session.value = res.session || null;
    emptyMessage.value = res.message || emptyMessage.value;
    totalAvailable.value = res.total_available || 0;
    // Nilai awal sebelum ada jawaban (nanti diperbarui live tiap jawaban).
    liveHasMore.value = !!res.session && res.session.has_more === true;
    liveRemaining.value = Math.max(
      totalAvailable.value - ((res.session && res.session.seen_in_section) || 0),
      0
    );
    summary.value = {
      answered: res.practice_answered || 0,
      correct: res.practice_correct || 0,
    };
    if (res.message && questions.value.length) toast.add({ title: res.message, color: "amber" });
  } catch (e) {
    questions.value = [];
    session.value = null;
    loadError.value = (e && e.data && e.data.error) || "Latihan tidak dapat dimuat.";
  } finally {
    loading.value = false;
  }
};

const close = () => emit("close");

watch(() => props.open, (v) => { if (v) load(); });
</script>