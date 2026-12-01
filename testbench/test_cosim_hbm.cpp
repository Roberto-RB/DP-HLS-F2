// Co-simulation testbench for the HBM variant (src/seq_align_multiple_hbm.cpp).
// Same random sequence pair and penalties as the DP-HLS C-simulation testbench,
// replicated in all N_BLOCKS blocks, with the flat buffer layout used by the m_axi interfaces.
#include <string>
#include <vector>
#include <array>
#include <map>
#include <memory>
#include <iostream>
#include "params.h"
#include "seq_align_multiple_hbm.h"
#include "host_utils.h"
#include "solutions.h"
#include "debug.h"

using namespace std;

#ifndef INPUT_QUERY_LENGTH
#define INPUT_QUERY_LENGTH MAX_QUERY_LENGTH
#endif
#ifndef INPUT_REFERENCE_LENGTH
#define INPUT_REFERENCE_LENGTH MAX_REFERENCE_LENGTH
#endif

char_t base_to_num(char base)
{
    switch (base) {
    case 'A': return 0;
    case 'C': return 1;
    case 'G': return 2;
    case 'T': return 3;
    default:  return 0;
    }
}

struct Penalties_sol { float extend; float open; float linear_gap; float match; float mismatch; };

int main()
{
    char alphabet[4] = {'A', 'T', 'G', 'C'};
    std::string query_string = Random::Sequence<4>(alphabet, INPUT_QUERY_LENGTH);
    std::string reference_string = Random::Sequence<4>(alphabet, INPUT_REFERENCE_LENGTH);

    Penalties penalties[N_BLOCKS];
    for (int i = 0; i < N_BLOCKS; i++) {
        penalties[i].extend = -1; penalties[i].open = -1;
        penalties[i].match = 3;   penalties[i].mismatch = -1;
    }
    Penalties_sol penalties_sol;
    penalties_sol.extend = -1; penalties_sol.open = -1;
    penalties_sol.match = 3;   penalties_sol.mismatch = -1; penalties_sol.linear_gap = 0;

    if (query_string.size() > MAX_QUERY_LENGTH || reference_string.size() > MAX_REFERENCE_LENGTH) {
        std::cerr << "Sequence longer than the configured maximum" << std::endl;
        return 1;
    }

    // Flat buffers (HBM kernel layout): block b occupies [b*MAX, (b+1)*MAX)
    std::vector<char_t> querys_flat((size_t)N_BLOCKS * MAX_QUERY_LENGTH);
    std::vector<char_t> references_flat((size_t)N_BLOCKS * MAX_REFERENCE_LENGTH);
    std::vector<tbr_t>  tb_streams_flat((size_t)N_BLOCKS * (MAX_QUERY_LENGTH + MAX_REFERENCE_LENGTH));
    idx_t qry_lengths[N_BLOCKS], ref_lengths[N_BLOCKS];
    idx_t tb_is[N_BLOCKS], tb_js[N_BLOCKS];

    for (int b = 0; b < N_BLOCKS; b++) {
        for (size_t i = 0; i < query_string.size(); i++)
            querys_flat[(size_t)b * MAX_QUERY_LENGTH + i] = base_to_num(query_string[i]);
        for (size_t i = 0; i < reference_string.size(); i++)
            references_flat[(size_t)b * MAX_REFERENCE_LENGTH + i] = base_to_num(reference_string[i]);
        qry_lengths[b] = query_string.size();
        ref_lengths[b] = reference_string.size();
    }

    cout << "Kernel Started" << endl;
    seq_align_multiple_static(querys_flat.data(), references_flat.data(),
                              qry_lengths, ref_lengths, penalties,
                              tb_is, tb_js, tb_streams_flat.data());

    // Solucao em software
    auto sol_score_mat = std::make_unique<array<array<array<float, MAX_REFERENCE_LENGTH>, MAX_QUERY_LENGTH>, N_LAYERS>>();
    auto sol_tb_mat = std::make_unique<array<array<string, MAX_REFERENCE_LENGTH>, MAX_QUERY_LENGTH>>();
    map<string, string> alignments;
    global_affine_solution<Penalties_sol, MAX_QUERY_LENGTH, MAX_REFERENCE_LENGTH, N_LAYERS>(
        query_string, reference_string, penalties_sol, *sol_score_mat, *sol_tb_mat, alignments);

    // Rebuild the alignment of each block
    static tbr_t tb_streams_host[N_BLOCKS][MAX_REFERENCE_LENGTH + MAX_QUERY_LENGTH];
    int tb_query_lengths[N_BLOCKS], tb_reference_lengths[N_BLOCKS];
    string query_string_blocks[N_BLOCKS], reference_string_blocks[N_BLOCKS];
    for (int b = 0; b < N_BLOCKS; b++) {
        tb_query_lengths[b] = (int) tb_is[b];
        tb_reference_lengths[b] = (int) tb_js[b];
        query_string_blocks[b] = query_string;
        reference_string_blocks[b] = reference_string;
        for (int i = 0; i < MAX_QUERY_LENGTH + MAX_REFERENCE_LENGTH; i++)
            tb_streams_host[b][i] = tb_streams_flat[(size_t)b * (MAX_QUERY_LENGTH + MAX_REFERENCE_LENGTH) + i];
    }
    array<map<string, string>, N_BLOCKS> kernel_alignments =
        HostUtils::Sequence::ReconstructTracebackBlocks<tbr_t, N_BLOCKS, MAX_QUERY_LENGTH, MAX_REFERENCE_LENGTH>(
            query_string_blocks, reference_string_blocks,
            tb_query_lengths, tb_reference_lengths, tb_streams_host);

    auto strip = [](const std::string &s) { std::string o; for (char c : s) if (c != '_') o += c; return o; };
    auto signature = [](const std::string &q, const std::string &r) {
        std::array<int, 4> s = {0, 0, 0, 0};   // acertos, trocas, colunas de gap, corridas de gap
        char prev = 'n';
        for (size_t i = 0; i < q.size() && i < r.size(); i++) {
            char t = (q[i] == '_') ? 'q' : (r[i] == '_') ? 'r' : (q[i] == r[i] ? 'm' : 'x');
            if (t == 'm') s[0]++; else if (t == 'x') s[1]++; else { s[2]++; if (t != prev) s[3]++; }
            prev = t;
        }
        return s;
    };
    auto sol_sig = signature(alignments["query"], alignments["reference"]);
    int valid = 0, same_sig = 0, same_as_block0 = 0;
    for (int b = 0; b < N_BLOCKS; b++) {
        const std::string &kq = kernel_alignments[b]["query"];
        const std::string &kr = kernel_alignments[b]["reference"];
        if (strip(kq) == query_string && strip(kr) == reference_string) valid++;
        if (signature(kq, kr) == sol_sig) same_sig++;
        if (kq == kernel_alignments[0]["query"] && kr == kernel_alignments[0]["reference"]) same_as_block0++;
    }
    cout << "CHECK: valid=" << valid << "/" << N_BLOCKS
         << " same_score_profile=" << same_sig << "/" << N_BLOCKS
         << " same_as_block0=" << same_as_block0 << "/" << N_BLOCKS << endl;
    // Pontuacao do alinhamento: acerto +3, troca -1, open=-1, ext=-1.
    // extra=0: gap de k colunas custa open+(k-1)*ext ; extra=1: open+k*ext
    auto score = [](const std::string &q, const std::string &r, int extra) {
        int s = 0; char prev = 'n';
        for (size_t i = 0; i < q.size() && i < r.size(); i++) {
            char t = (q[i] == '_') ? 'q' : (r[i] == '_') ? 'r' : (q[i] == r[i] ? 'm' : 'x');
            if (t == 'm') s += 3;
            else if (t == 'x') s += -1;
            else s += (t != prev) ? (-1 - extra) : -1;
            prev = t;
        }
        return s;
    };
    for (int extra = 0; extra < 2; extra++)
        cout << "SCORES: convencao" << extra
             << " solucao=" << score(alignments["query"], alignments["reference"], extra)
             << " kernel=" << score(kernel_alignments[0]["query"], kernel_alignments[0]["reference"], extra) << endl;
    return 0;
}
